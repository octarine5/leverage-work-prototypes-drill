# Flashcards (Ads Event Pipeline)

1. Q: Why do ad events matter?  
   A: They are the feedback loop for optimization, measurement, reporting, and billing; degraded events hurt decisions.

2. Q: What problem did growing tokens cause?  
   A: Tokens are cached on client devices; larger payloads raise memory/performance risk.

3. Q: What did the Ads Metadata Registry change?  
   A: Tracking metadata moved to a registry; tokens carry references (ad_id, metadata_id, event_name) instead of full payloads.

4. Q: Why centralize decrypt/enrich/hash work?  
   A: To avoid per-consumer duplication and publish a single unified contract to downstream systems.

5. Q: Who are the downstream consumers in the evolved design?  
   A: Frequency capping, Ads Metrics (stream + offline correction), Ads Sessionizer, Ads Event Handler (vendor callbacks).

6. Q: Why does Ads Metrics keep an offline path?  
   A: To correct inaccuracies from streaming ingestion and deliver accurate metrics.

7. Q: Why is sessionization downstream of raw events?  
   A: Building sessions after raw events yields correct sequencing for reporting/insights.

8. Q: What new capabilities did the pipeline unlock?  
   A: Reuse for display ads, programmatic buying with many trackers, GDPR opt-out signals, and new event types like clicks/QR scans.

9. Q: Where in code is token embedding shown?  
   A: `build_workload()` baseline payload includes `tracking_urls`.

10. Q: Where is the reference token + registry lookup shown?  
    A: `build_workload()` improved payload uses `metadata_id`; `run_improved()` fetches `registry[payload["metadata_id"]]`.

11. Q: Where is centralized decrypt/enrich/hash performed once?  
    A: `run_improved()` parses the token once, enriches from registry, hashes once, then fans out to consumers.

