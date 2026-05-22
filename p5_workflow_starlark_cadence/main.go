package main

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"reflect"
	"time"

	"go.starlark.net/starlark"
)

// -------------------- History (Cadence-like replay core) --------------------

type Event struct {
	Type string                 `json:"type"`
	Key  string                 `json:"key,omitempty"`
	Data map[string]any         `json:"data,omitempty"`
}

type History struct {
	Events []Event
	Cursor int
}

func (h *History) record(ev Event) {
	h.Events = append(h.Events, ev)
}

func (h *History) next(expectedType string, key string) (Event, bool) {
	if h.Cursor >= len(h.Events) {
		return Event{}, false
	}
	ev := h.Events[h.Cursor]
	if ev.Type != expectedType || ev.Key != key {
		return Event{}, false
	}
	h.Cursor++
	return ev, true
}

func (h *History) clone() *History {
	events := append([]Event(nil), h.Events...)
	return &History{Events: events}
}

// -------------------- Baseline: JSON step DSL runner --------------------
// Mirrors how DSLs get awkward for anything beyond simple linear flows.

type DSLStep struct {
	Op   string                 `json:"op"`
	Args map[string]any         `json:"args,omitempty"`
}

func runBaselineDSL(steps []DSLStep, doHTTP func(string) (string, error)) (map[string]any, error) {
	out := map[string]any{}
	for _, s := range steps {
		switch s.Op {
		case "sleep":
			seconds, ok := s.Args["seconds"].(float64)
			if !ok {
				return nil, errors.New("sleep.seconds must be a number")
			}
			time.Sleep(time.Duration(seconds * float64(time.Second)))
		case "uuid":
			u, err := randomUUID()
			if err != nil {
				return nil, err
			}
			out["uuid"] = u
		case "http.do":
			url, ok := s.Args["url"].(string)
			if !ok {
				return nil, errors.New("http.do.url must be a string")
			}
			body, err := doHTTP(url)
			if err != nil {
				return nil, err
			}
			out["http_body_len"] = len(body)
		default:
			return nil, fmt.Errorf("unknown op: %s", s.Op)
		}
	}
	return out, nil
}

// -------------------- Improved: “Mini Starlark Worker” --------------------

type Worker struct {
	H      *History
	DoHTTP func(url string) (string, error)
}

func (w *Worker) starlarkBuiltins() starlark.StringDict {
	return starlark.StringDict{
		"sleep": starlark.NewBuiltin("sleep", w.builtinSleep),
		"uuid":  starlark.NewBuiltin("uuid", w.builtinUUID),
		"http":  starlark.NewBuiltin("http", w.builtinHTTPModule),
	}
}

func (w *Worker) builtinSleep(thread *starlark.Thread, fn *starlark.Builtin, args starlark.Tuple, kwargs []starlark.Tuple) (starlark.Value, error) {
	var seconds int
	if err := starlark.UnpackArgs("sleep", args, kwargs, "seconds", &seconds); err != nil {
		return nil, err
	}

	if _, ok := w.H.next("TimerScheduled", "sleep"); ok {
		return starlark.None, nil
	}

	w.H.record(Event{Type: "TimerScheduled", Key: "sleep", Data: map[string]any{"seconds": seconds}})
	return starlark.None, nil
}

func (w *Worker) builtinUUID(thread *starlark.Thread, fn *starlark.Builtin, args starlark.Tuple, kwargs []starlark.Tuple) (starlark.Value, error) {
	if ev, ok := w.H.next("SideEffectRecorded", "uuid"); ok {
		return starlark.String(ev.Data["value"].(string)), nil
	}
	u, err := randomUUID()
	if err != nil {
		return nil, err
	}
	w.H.record(Event{Type: "SideEffectRecorded", Key: "uuid", Data: map[string]any{"value": u}})
	return starlark.String(u), nil
}

func (w *Worker) builtinHTTPModule(thread *starlark.Thread, fn *starlark.Builtin, args starlark.Tuple, kwargs []starlark.Tuple) (starlark.Value, error) {
	mod := starlark.StringDict{
		"do": starlark.NewBuiltin("http.do", w.builtinHTTPDo),
	}
	return starlarkstructFromDict(mod), nil
}

func (w *Worker) builtinHTTPDo(thread *starlark.Thread, fn *starlark.Builtin, args starlark.Tuple, kwargs []starlark.Tuple) (starlark.Value, error) {
	var url string
	if err := starlark.UnpackArgs("http.do", args, kwargs, "url", &url); err != nil {
		return nil, err
	}

	if ev, ok := w.H.next("ActivityResult", "http.do"); ok {
		body := ev.Data["body"].(string)
		return starlark.String(body), nil
	}

	body, err := w.DoHTTP(url)
	if err != nil {
		return nil, err
	}
	w.H.record(Event{Type: "ActivityResult", Key: "http.do", Data: map[string]any{"url": url, "body": body}})
	return starlark.String(body), nil
}

func (w *Worker) ExecuteStarlarkWorkflow(starSource string, fnName string, p1, p2 string) (starlark.Value, error) {
	thread := &starlark.Thread{Name: "starlark-worker"}
	globals, err := starlark.ExecFile(thread, "workflow.star", starSource, w.starlarkBuiltins())
	if err != nil {
		return nil, err
	}
	fn, ok := globals[fnName].(*starlark.Function)
	if !ok {
		return nil, fmt.Errorf("function %q not found", fnName)
	}
	return starlark.Call(thread, fn, starlark.Tuple{starlark.String(p1), starlark.String(p2)}, nil)
}

// -------------------- Tarball loader --------------------

func packStarFiles(files map[string]string) ([]byte, error) {
	var buf bytes.Buffer
	gz := gzip.NewWriter(&buf)
	tw := tar.NewWriter(gz)
	for name, contents := range files {
		if err := tw.WriteHeader(&tar.Header{
			Name: name,
			Mode: 0o644,
			Size: int64(len(contents)),
		}); err != nil {
			return nil, err
		}
		if _, err := tw.Write([]byte(contents)); err != nil {
			return nil, err
		}
	}
	if err := tw.Close(); err != nil {
		return nil, err
	}
	if err := gz.Close(); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}

func unpackTarGz(tgz []byte) (map[string]string, error) {
	out := map[string]string{}
	zr, err := gzip.NewReader(bytes.NewReader(tgz))
	if err != nil {
		return nil, err
	}
	defer zr.Close()

	tr := tar.NewReader(zr)
	for {
		hdr, err := tr.Next()
		if err == io.EOF {
			break
		}
		if err != nil {
			return nil, err
		}
		if hdr.FileInfo().IsDir() {
			continue
		}
		b, err := io.ReadAll(tr)
		if err != nil {
			return nil, err
		}
		out[hdr.Name] = string(b)
	}
	return out, nil
}

func loadWorkflowFromBundle(bundle []byte, entry string) (string, error) {
	files, err := unpackTarGz(bundle)
	if err != nil {
		return "", err
	}
	src, ok := files[entry]
	if !ok {
		return "", fmt.Errorf("entry %q not found in bundle", entry)
	}
	return src, nil
}

// -------------------- Benchmark harness --------------------

type benchResult struct {
	Name string
	RunN int
	Time time.Duration
	Err  error
}

func benchmark(name string, runs int, f func() error) benchResult {
	start := time.Now()
	for i := 0; i < runs; i++ {
		if err := f(); err != nil {
			return benchResult{Name: name, RunN: runs, Time: time.Since(start), Err: err}
		}
	}
	return benchResult{Name: name, RunN: runs, Time: time.Since(start)}
}

// -------------------- Utilities --------------------

func randomUUID() (string, error) {
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return hex.EncodeToString(b), nil
}

func chooseHTTPActivity() func(string) (string, error) {
	if os.Getenv("REAL_HTTP") == "" {
		return func(url string) (string, error) {
			return fmt.Sprintf("stubbed-response-from-%s", url), nil
		}
	}

	return func(url string) (string, error) {
		resp, err := http.Get(url)
		if err != nil {
			return "", err
		}
		defer resp.Body.Close()
		body, err := io.ReadAll(resp.Body)
		return string(body), err
	}
}

func historyEqual(a, b *History) bool {
	return reflect.DeepEqual(a.Events, b.Events)
}

// Minimal struct-like module wrapper for Starlark.
type starlarkstruct struct{ d starlark.StringDict }

func starlarkstructFromDict(d starlark.StringDict) starlark.Value {
	return &starlarkstruct{d: d}
}

func (s *starlarkstruct) String() string        { return "<module>" }
func (s *starlarkstruct) Type() string          { return "module" }
func (s *starlarkstruct) Freeze()               {}
func (s *starlarkstruct) Truth() starlark.Bool  { return starlark.True }
func (s *starlarkstruct) Hash() (uint32, error) { return 0, fmt.Errorf("unhashable") }
func (s *starlarkstruct) Attr(name string) (starlark.Value, error) {
	if v, ok := s.d[name]; ok {
		return v, nil
	}
	return nil, nil
}
func (s *starlarkstruct) AttrNames() []string {
	out := make([]string, 0, len(s.d))
	for k := range s.d {
		out = append(out, k)
	}
	return out
}

// -------------------- Demo + benchmark --------------------

func main() {
	// Same shape as the post: sleep + uuid + http.do + arguments.
	starWorkflow := `
def my_workflow(p1, p2):
    sleep(seconds=1)
    u = uuid()
    body = http.do(url=p1)
    return {"uuid": u, "body_len": len(body), "p2": p2}
`

	bundle, err := packStarFiles(map[string]string{"workflow.star": starWorkflow})
	if err != nil {
		panic(err)
	}
	loadedStar, err := loadWorkflowFromBundle(bundle, "workflow.star")
	if err != nil {
		panic(err)
	}

	// Baseline DSL (linear steps; no loops/conditions).
	stepsJSON := `
[
  {"op":"sleep", "args":{"seconds":1}},
  {"op":"uuid"},
  {"op":"http.do", "args":{"url":"https://example.com"}}
]`
	var steps []DSLStep
	if err := json.Unmarshal([]byte(stepsJSON), &steps); err != nil {
		panic(err)
	}

	doHTTP := chooseHTTPActivity()
	const runs = 5
	targetURL := "https://example.com"
	p2 := "tenant-A"

	baseline := benchmark("BaselineDSL", runs, func() error {
		_, err := runBaselineDSL(steps, doHTTP)
		return err
	})

	improved := benchmark("Starlark+Replay", runs, func() error {
		// First execution records events.
		h := &History{}
		w := &Worker{H: h, DoHTTP: doHTTP}
		if _, err := w.ExecuteStarlarkWorkflow(loadedStar, "my_workflow", targetURL, p2); err != nil {
			return err
		}

		// Replay uses recorded history and must not diverge.
		replayHistory := h.clone()
		wReplay := &Worker{H: replayHistory, DoHTTP: doHTTP}
		if _, err := wReplay.ExecuteStarlarkWorkflow(loadedStar, "my_workflow", targetURL, p2); err != nil {
			return err
		}
		if !historyEqual(h, replayHistory) {
			return errors.New("history diverged on replay")
		}
		return nil
	})

	fmt.Println("\nMini Starlark Worker benchmark (HTTP stubbed unless REAL_HTTP=1):")
	fmt.Printf("%-18s %-8s %-12s\n", "Variant", "Runs", "TotalTime")
	printBench(baseline)
	printBench(improved)

	fmt.Println("\nSample recorded history from the improved path:")
	sampleHistory := &History{}
	w := &Worker{H: sampleHistory, DoHTTP: doHTTP}
	if _, err := w.ExecuteStarlarkWorkflow(loadedStar, "my_workflow", targetURL, p2); err != nil {
		panic(err)
	}
	for i, ev := range sampleHistory.Events {
		fmt.Printf("  %d: %+v\n", i, ev)
	}
}

func printBench(res benchResult) {
	if res.Err != nil {
		fmt.Printf("%-18s %-8d %-12v (err: %v)\n", res.Name, res.RunN, res.Time, res.Err)
		return
	}
	fmt.Printf("%-18s %-8d %-12s\n", res.Name, res.RunN, res.Time)
}
