#include <array>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <functional>
#include <iomanip>
#include <iostream>
#include <optional>
#include <random>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

using Clock = std::chrono::steady_clock;

struct Signals {
    double relevance;
    double popularity;
    double brand_trust;
    double merchant_boost;
};

// Tokenization for a tiny arithmetic DSL.
enum class TokenType { Number, Identifier, Plus, Minus, Star, Slash, LParen, RParen };

struct Token {
    TokenType type;
    double value{0.0};
    std::string text;
};

struct RpnOp {
    enum class Type { PushConst, PushVar, Add, Sub, Mul, Div };
    Type type;
    double value{0.0};
    std::string name;
};

struct Instr {
    enum class Op { PushConst, PushVarIdx, Add, Sub, Mul, Div };
    Op op;
    double value{0.0};
    std::size_t index{0};
};

const std::vector<std::string> kVariableNames = {
    "relevance",
    "popularity",
    "brand_trust",
    "merchant_boost",
};

double to_ms(const Clock::duration& d) {
    return std::chrono::duration_cast<std::chrono::duration<double, std::milli>>(d).count();
}

bool is_identifier_start(char c) {
    return std::isalpha(static_cast<unsigned char>(c)) || c == '_';
}

bool is_identifier_part(char c) {
    return std::isalnum(static_cast<unsigned char>(c)) || c == '_';
}

std::vector<Token> tokenize(const std::string& expr) {
    std::vector<Token> tokens;
    for (std::size_t i = 0; i < expr.size();) {
        char c = expr[i];
        if (std::isspace(static_cast<unsigned char>(c))) {
            ++i;
            continue;
        }
        if (std::isdigit(static_cast<unsigned char>(c)) ||
            (c == '-' && i + 1 < expr.size() && std::isdigit(static_cast<unsigned char>(expr[i + 1])))) {
            std::size_t consumed = 0;
            double value = std::stod(expr.substr(i), &consumed);
            tokens.push_back({TokenType::Number, value, expr.substr(i, consumed)});
            i += consumed;
            continue;
        }
        if (is_identifier_start(c)) {
            std::size_t start = i;
            while (i < expr.size() && is_identifier_part(expr[i])) {
                ++i;
            }
            tokens.push_back({TokenType::Identifier, 0.0, expr.substr(start, i - start)});
            continue;
        }
        switch (c) {
            case '+':
                tokens.push_back({TokenType::Plus, 0.0, "+"});
                break;
            case '-':
                tokens.push_back({TokenType::Minus, 0.0, "-"});
                break;
            case '*':
                tokens.push_back({TokenType::Star, 0.0, "*"});
                break;
            case '/':
                tokens.push_back({TokenType::Slash, 0.0, "/"});
                break;
            case '(':
                tokens.push_back({TokenType::LParen, 0.0, "("});
                break;
            case ')':
                tokens.push_back({TokenType::RParen, 0.0, ")"});
                break;
            default:
                throw std::runtime_error(std::string("Unexpected character in DSL: ") + c);
        }
        ++i;
    }
    return tokens;
}

int precedence(TokenType t) {
    if (t == TokenType::Plus || t == TokenType::Minus) return 1;
    if (t == TokenType::Star || t == TokenType::Slash) return 2;
    return 0;
}

std::vector<RpnOp> parse_to_rpn(const std::string& expr) {
    auto tokens = tokenize(expr);
    std::vector<RpnOp> output;
    std::vector<Token> stack;

    for (const auto& tok : tokens) {
        if (tok.type == TokenType::Number) {
            output.push_back({RpnOp::Type::PushConst, tok.value, tok.text});
        } else if (tok.type == TokenType::Identifier) {
            output.push_back({RpnOp::Type::PushVar, 0.0, tok.text});
        } else if (tok.type == TokenType::Plus || tok.type == TokenType::Minus ||
                   tok.type == TokenType::Star || tok.type == TokenType::Slash) {
            while (!stack.empty()) {
                TokenType top = stack.back().type;
                if ((precedence(top) > precedence(tok.type)) ||
                    (precedence(top) == precedence(tok.type) && tok.type != TokenType::LParen)) {
                    output.push_back({top == TokenType::Plus ? RpnOp::Type::Add
                                                             : top == TokenType::Minus ? RpnOp::Type::Sub
                                                             : top == TokenType::Star ? RpnOp::Type::Mul
                                                             : RpnOp::Type::Div,
                                       0.0,
                                       {}});
                    stack.pop_back();
                } else {
                    break;
                }
            }
            stack.push_back(tok);
        } else if (tok.type == TokenType::LParen) {
            stack.push_back(tok);
        } else if (tok.type == TokenType::RParen) {
            while (!stack.empty() && stack.back().type != TokenType::LParen) {
                TokenType top = stack.back().type;
                output.push_back({top == TokenType::Plus ? RpnOp::Type::Add
                                                         : top == TokenType::Minus ? RpnOp::Type::Sub
                                                         : top == TokenType::Star ? RpnOp::Type::Mul
                                                         : RpnOp::Type::Div,
                                   0.0,
                                   {}});
                stack.pop_back();
            }
            if (stack.empty() || stack.back().type != TokenType::LParen) {
                throw std::runtime_error("Mismatched parentheses in DSL");
            }
            stack.pop_back();
        }
    }
    while (!stack.empty()) {
        TokenType top = stack.back().type;
        if (top == TokenType::LParen || top == TokenType::RParen) {
            throw std::runtime_error("Mismatched parentheses in DSL");
        }
        output.push_back({top == TokenType::Plus ? RpnOp::Type::Add
                                                 : top == TokenType::Minus ? RpnOp::Type::Sub
                                                 : top == TokenType::Star ? RpnOp::Type::Mul
                                                 : RpnOp::Type::Div,
                           0.0,
                           {}});
        stack.pop_back();
    }
    return output;
}

std::optional<std::size_t> variable_index(const std::string& name) {
    for (std::size_t i = 0; i < kVariableNames.size(); ++i) {
        if (kVariableNames[i] == name) return i;
    }
    return std::nullopt;
}

std::vector<Instr> compile_turbo(const std::vector<RpnOp>& rpn) {
    std::vector<Instr> code;
    code.reserve(rpn.size());
    for (const auto& op : rpn) {
        switch (op.type) {
            case RpnOp::Type::PushConst:
                code.push_back({Instr::Op::PushConst, op.value, 0});
                break;
            case RpnOp::Type::PushVar: {
                auto idx = variable_index(op.name);
                if (!idx.has_value()) {
                    throw std::runtime_error("Unknown variable in DSL: " + op.name);
                }
                code.push_back({Instr::Op::PushVarIdx, 0.0, idx.value()});
                break;
            }
            case RpnOp::Type::Add:
                code.push_back({Instr::Op::Add, 0.0, 0});
                break;
            case RpnOp::Type::Sub:
                code.push_back({Instr::Op::Sub, 0.0, 0});
                break;
            case RpnOp::Type::Mul:
                code.push_back({Instr::Op::Mul, 0.0, 0});
                break;
            case RpnOp::Type::Div:
                code.push_back({Instr::Op::Div, 0.0, 0});
                break;
        }
    }
    return code;
}

double eval_baseline(const std::vector<RpnOp>& rpn, const std::unordered_map<std::string, double>& signals) {
    std::vector<double> stack;
    stack.reserve(rpn.size());
    for (const auto& op : rpn) {
        switch (op.type) {
            case RpnOp::Type::PushConst:
                stack.push_back(op.value);
                break;
            case RpnOp::Type::PushVar: {
                auto it = signals.find(op.name);
                if (it == signals.end()) throw std::runtime_error("Missing signal: " + op.name);
                stack.push_back(it->second);
                break;
            }
            case RpnOp::Type::Add: {
                double b = stack.back();
                stack.pop_back();
                double a = stack.back();
                stack.pop_back();
                stack.push_back(a + b);
                break;
            }
            case RpnOp::Type::Sub: {
                double b = stack.back();
                stack.pop_back();
                double a = stack.back();
                stack.pop_back();
                stack.push_back(a - b);
                break;
            }
            case RpnOp::Type::Mul: {
                double b = stack.back();
                stack.pop_back();
                double a = stack.back();
                stack.pop_back();
                stack.push_back(a * b);
                break;
            }
            case RpnOp::Type::Div: {
                double b = stack.back();
                stack.pop_back();
                double a = stack.back();
                stack.pop_back();
                stack.push_back(a / b);
                break;
            }
        }
    }
    return stack.empty() ? 0.0 : stack.back();
}

double eval_turbo(const std::vector<Instr>& code, const std::array<double, 4>& signals) {
    std::vector<double> stack;
    stack.reserve(code.size());
    for (const auto& ins : code) {
        switch (ins.op) {
            case Instr::Op::PushConst:
                stack.push_back(ins.value);
                break;
            case Instr::Op::PushVarIdx:
                stack.push_back(signals[ins.index]);
                break;
            case Instr::Op::Add: {
                double b = stack.back();
                stack.pop_back();
                double a = stack.back();
                stack.pop_back();
                stack.push_back(a + b);
                break;
            }
            case Instr::Op::Sub: {
                double b = stack.back();
                stack.pop_back();
                double a = stack.back();
                stack.pop_back();
                stack.push_back(a - b);
                break;
            }
            case Instr::Op::Mul: {
                double b = stack.back();
                stack.pop_back();
                double a = stack.back();
                stack.pop_back();
                stack.push_back(a * b);
                break;
            }
            case Instr::Op::Div: {
                double b = stack.back();
                stack.pop_back();
                double a = stack.back();
                stack.pop_back();
                stack.push_back(a / b);
                break;
            }
        }
    }
    return stack.empty() ? 0.0 : stack.back();
}

double mean(const std::vector<double>& values) {
    if (values.empty()) return 0.0;
    double sum = 0.0;
    for (double v : values) sum += v;
    return sum / static_cast<double>(values.size());
}

bool within_tolerance(double baseline, double candidate, double tolerance) {
    if (baseline == 0.0) return false;
    double delta = std::abs(baseline - candidate);
    return (delta / baseline) <= tolerance;
}

std::vector<Signals> generate_signals(std::size_t count) {
    std::vector<Signals> docs;
    docs.reserve(count);
    std::mt19937 rng(std::random_device{}());
    std::uniform_real_distribution<double> dist(0.0, 1.0);

    for (std::size_t i = 0; i < count; ++i) {
        docs.push_back(Signals{dist(rng), dist(rng), dist(rng), dist(rng)});
    }
    return docs;
}

std::vector<std::unordered_map<std::string, double>> build_baseline_signals(const std::vector<Signals>& docs) {
    std::vector<std::unordered_map<std::string, double>> out;
    out.reserve(docs.size());
    for (const auto& d : docs) {
        std::unordered_map<std::string, double> map;
        map.reserve(kVariableNames.size());
        map.emplace("relevance", d.relevance);
        map.emplace("popularity", d.popularity);
        map.emplace("brand_trust", d.brand_trust);
        map.emplace("merchant_boost", d.merchant_boost);
        out.push_back(std::move(map));
    }
    return out;
}

std::vector<std::array<double, 4>> build_turbo_signals(const std::vector<Signals>& docs) {
    std::vector<std::array<double, 4>> out;
    out.reserve(docs.size());
    for (const auto& d : docs) {
        out.push_back(std::array<double, 4>{d.relevance, d.popularity, d.brand_trust, d.merchant_boost});
    }
    return out;
}

double run_baseline_trials(const std::vector<RpnOp>& rpn,
                           const std::vector<std::unordered_map<std::string, double>>& signals,
                           std::size_t iterations) {
    auto start = Clock::now();
    for (std::size_t iter = 0; iter < iterations; ++iter) {
        for (const auto& doc : signals) {
            (void)eval_baseline(rpn, doc);
        }
    }
    return to_ms(Clock::now() - start);
}

double run_turbo_trials(const std::vector<Instr>& code,
                        const std::vector<std::array<double, 4>>& signals,
                        std::size_t iterations) {
    auto start = Clock::now();
    for (std::size_t iter = 0; iter < iterations; ++iter) {
        for (const auto& doc : signals) {
            (void)eval_turbo(code, doc);
        }
    }
    return to_ms(Clock::now() - start);
}

std::string default_expression() {
    return "0.40*relevance + 0.40*popularity + 0.15*brand_trust + 0.05*merchant_boost";
}

std::string read_expression() {
    const char* env = std::getenv("RANKFLOW_EXPR");
    if (env && std::string(env).size() > 0) {
        return std::string(env);
    }
    return default_expression();
}

int main(int argc, char** argv) {
    std::size_t num_docs = 200000;
    std::size_t iterations = 5;
    std::size_t trials = 3;
    if (argc >= 2) num_docs = static_cast<std::size_t>(std::stoull(argv[1]));
    if (argc >= 3) iterations = static_cast<std::size_t>(std::stoull(argv[2]));
    if (argc >= 4) trials = static_cast<std::size_t>(std::stoull(argv[3]));

    const std::string expression = read_expression();
    std::cout << "DSL expression: " << expression << "\n";
    std::cout << "Docs: " << num_docs << " | iterations per trial: " << iterations
              << " | trials: " << trials << "\n";

    auto docs = generate_signals(num_docs);
    auto baseline_signals = build_baseline_signals(docs);
    auto turbo_signals = build_turbo_signals(docs);

    auto parse_start = Clock::now();
    auto rpn = parse_to_rpn(expression);
    double parse_ms = to_ms(Clock::now() - parse_start);

    auto compile_start = Clock::now();
    auto bytecode = compile_turbo(rpn);
    double compile_ms = to_ms(Clock::now() - compile_start);

    std::cout << std::fixed << std::setprecision(2);
    std::cout << "Parse time (shared): " << parse_ms << " ms\n";
    std::cout << "Compile time (turbo): " << compile_ms << " ms\n\n";

    std::vector<double> baseline_eval_ms;
    std::vector<double> turbo_eval_ms;
    baseline_eval_ms.reserve(trials);
    turbo_eval_ms.reserve(trials);

    const double docs_per_trial = static_cast<double>(num_docs * iterations);

    for (std::size_t t = 0; t < trials; ++t) {
        double b_ms = run_baseline_trials(rpn, baseline_signals, iterations);
        double t_ms = run_turbo_trials(bytecode, turbo_signals, iterations);
        baseline_eval_ms.push_back(b_ms);
        turbo_eval_ms.push_back(t_ms);

        double b_throughput = docs_per_trial / (b_ms / 1000.0);
        double t_throughput = docs_per_trial / (t_ms / 1000.0);

        std::cout << "Trial " << (t + 1) << ":\n";
        std::cout << "  Baseline eval: " << b_ms << " ms | " << b_throughput << " docs/sec\n";
        std::cout << "  Turbo eval   : " << t_ms << " ms | " << t_throughput << " docs/sec\n";
    }

    double baseline_mean = mean(baseline_eval_ms);
    double turbo_mean = mean(turbo_eval_ms);
    double baseline_mean_docs = docs_per_trial / (baseline_mean / 1000.0);
    double turbo_mean_docs = docs_per_trial / (turbo_mean / 1000.0);
    double speedup = baseline_mean / turbo_mean;
    double tolerance = 0.02;
    bool significant = !within_tolerance(baseline_mean, turbo_mean, tolerance);
    double relative_delta = (baseline_mean - turbo_mean) / baseline_mean * 100.0;

    std::cout << "\nMeans across trials:\n";
    std::cout << "  Baseline eval: " << baseline_mean << " ms | " << baseline_mean_docs << " docs/sec\n";
    std::cout << "  Turbo eval   : " << turbo_mean << " ms | " << turbo_mean_docs << " docs/sec\n";
    std::cout << "  Speedup (baseline / turbo): " << speedup << "x\n";
    std::cout << "Perf check (±" << tolerance * 100 << "% tolerance vs baseline mean): "
              << (significant ? "SIGNIFICANT" : "INCONCLUSIVE (within noise)") << " | delta: "
              << relative_delta << "%\n";

    return 0;
}
