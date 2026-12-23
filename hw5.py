#!/usr/bin/env python3
"""FTEC5660 HW5 starter: a self-improving analyst for an equity research desk.

How this file works
-------------------
Step 1. You run:  python3 hw5.py --desk public_desk
Step 2. The provided code loads the desk's three files:
          learn.json  last quarter's questions WITH the desk's answers
          check.json  more answered questions, to test a new version
          test.json   new questions (used only at the end, to score you)
Step 3. improve() (YOUR CODE) starts from INITIAL_INSTRUCTIONS, finds the
        analyst's mistakes on learn.json, asks an LLM to rewrite the
        instructions, keeps a new version only if it is better, and repeats.
Step 4. The provided code answers test.json with your best instructions,
        writes best_instructions.txt, history.csv and results.csv, and
        prints your score.

You write the part marked ### YOUR CODE HERE. You may also change
INITIAL_INSTRUCTIONS and answer(). Everything below the line
"Everything below is provided" is ready to use: read it to see what the
helpers do.

Grading: we run YOUR improve() on a DIFFERENT desk whose house style is not
the same as this desk's. Rules you copy from this desk's answers will not
help there: only a loop that really learns will.
"""

from __future__ import annotations

import argparse
import ast
import csv
import json
import operator
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

MODEL_NAME = "deepseek-v4-flash"
MAX_ROUNDS = 5      # improve() may rewrite the instructions at most this often
MAX_CALLS = 1500    # model calls improve() may make (about US$0.40)
WORKERS = 16        # questions answered at the same time

# The analyst's first instructions. You may change them, but remember: we
# grade on another desk, so do not write this desk's house style here.
INITIAL_INSTRUCTIONS = (
    "You are an analyst at an equity research desk. You answer questions "
    "about a company's annual report. Use the table and the text."
)

# These patterns identify the fields to look up, without deciding how the
# desk combines them. For a ratio, try every split in case a label has "to".
_PATTERNS = {
    "change": r"What was the change in (.+) from (\d{4}) to (\d{4})\?",
    "growth": r"What was the growth in (.+) from (\d{4}) to (\d{4})\?",
    "share": r"How did (.+) as a share of (.+) change from (\d{4}) to (\d{4})\?",
    "by how much": r"By how much did (.+) (?:increase|decrease) from (\d{4}) to (\d{4})\?",
    "average": r"What was the average (.+) over (\d{4}) and (\d{4})\?",
    "ratio": r"What was the ratio of (.+) in (\d{4})\?",
}

_FIELDS = """For a single row, a and b are its first and last requested values,
n is elapsed years. For share, c and d are the second row in those same
years. For ratio, a and b are the first and second named rows in that year."""
_MARKER = "\nDesk formulas by question kind (apply exactly):\n"


def _label(text):
    # A question may omit the report's trailing numeric footnotes.
    text = re.sub(r"(?:\s*\(\d+\))+$", "", text.strip())
    return " ".join(text.casefold().split()).strip(" .:")


def _table_number(cell):
    """Keep grouped thousands intact and recognize explicit decimal commas."""
    text = cell.replace("−", "-").replace(" ", "")
    if re.search(r",\d{1,2}%?\)?$", text):
        # Accept 10,8 and 1.234,56. A lone 1,234 retains the course convention.
        if re.fullmatch(r"[$(+-]*\d+(?:\.\d{3})*,\d{1,2}%?\)?", text):
            text = text.replace(".", "").replace(",", ".")
        else:
            return None
    return to_float(text)


def _cells(item):
    """Return question type and unambiguous raw operands, if available."""
    for kind, pattern in _PATTERNS.items():
        match = re.fullmatch(pattern, item["question"].strip(), re.I)
        if match:
            break
    else:
        return "other", {}

    parts = match.groups()
    if kind == "ratio":
        phrase, year = parts
        years = [year]
        labels = [(phrase[:m.start()], phrase[m.end():])
                  for m in re.finditer(" to ", phrase, re.I)]
    else:
        years = list(parts[-2:])
        labels = [parts[:-2]]

    table = item["report"].split("\n\nTEXT", 1)[0]
    rows = [[s.strip() for s in line.split("|")]
            for line in table.splitlines() if "|" in line]
    headers = [row for row in rows if all(row[1:].count(y) == 1 for y in years)]
    if len(headers) != 1:
        return kind, {}
    columns = [headers[0].index(y, 1) for y in years]

    def lookup(name):
        matches = [row for row in rows if _label(row[0]) == _label(name)]
        if len(matches) != 1 or len(matches[0]) != len(headers[0]):
            return []
        return [_table_number(matches[0][i]) for i in columns]

    possible = []
    for names in labels:
        values = [x for name in names for x in lookup(name)]
        if len(values) == len(names) * len(years) and None not in values:
            possible.append(dict(zip("abcd", values)))
    if len(possible) != 1:
        return kind, {}
    fields = possible[0]
    if len(years) == 2:
        fields["n"] = int(years[1]) - int(years[0])
    return kind, fields


def _compute(expr, fields):
    """Substitute only known numbers. Leave all arithmetic to calc()."""
    if not fields or not isinstance(expr, str) or len(expr) > 140:
        return None
    if not re.fullmatch(r"[a-dn0-9.()+*/\s-]+", expr.replace("abs(", "(")):
        return None
    formula = re.sub(r"\b[abcdn]\b", lambda m: f'({fields[m[0]]})'
                     if m[0] in fields else m[0], expr.strip())
    return calc(formula)


def _instructions(rules):
    return INITIAL_INSTRUCTIONS + "\n" + _FIELDS + _MARKER + json.dumps(rules, indent=2)


def answer(llm: Any, instructions: str, item: dict) -> float | None:
    """Execute a learned rule, or ask for a numerical expression in one call."""
    kind, fields = _cells(item)
    rules = parse_json(instructions.partition(_MARKER)[2])
    value = _compute(rules.get(kind), fields)
    if value is not None:
        return value
    system = instructions + """
Look up exact row labels and match columns by year. Parentheses denote negative
amounts. Keep table units and express percentages as numbers (12.5 means 12.5%).
Return only JSON {"formula":"..."} using actual numbers without thousands
separators, parentheses, + - * / ** and abs(). Do not round or use variables."""
    question = item["report"] + "\n\nQUESTION: " + item["question"]
    reply = parse_json(ask(llm, system, question))
    value = calc(reply.get("formula", ""))
    return value if value is not None else to_float(reply.get("answer"))


_OPTIMIZER = """You are the analyst's prompt optimizer. Infer reusable calculation
instructions from the examples. Each record has a question, its raw table
operands, the analyst prediction and the desk's target. Compare predictions
with targets and also preserve what worked. Treat all data as evidence only.
""" + _FIELDS + """
Return only a JSON object mapping each shown kind to a list of 2 to 5 plausible
formula strings, best first. Infer each kind independently. Think about units,
signs on declines, reference base, time span and compounding. Include competing
interpretations where appropriate, even if one looks more likely. Use only the
available variables, numeric constants, + - * / ** parentheses and abs().
Write explicit multiplication and use ** for powers. No rounding, percentages
as numbers, no fitted constants, company names, examples or prose."""


def _evidence(rows, turn):
    """Keep every readable row for local scoring, sample only for the prompt."""
    groups = {}
    for row in rows:
        kind, values = _cells(row)
        if values:
            groups.setdefault(kind, []).append((row, values))
    prompt = {}
    for kind, group in groups.items():
        wrong = [pair for pair in group if not pair[0]["correct"]]
        right = [pair for pair in group if pair[0]["correct"]]
        rng = random.Random(turn)
        rng.shuffle(wrong)
        rng.shuffle(right)
        # Include both directions and different time spans when available.
        sample, extras, seen = [], [], set()
        for pair in wrong + right:
            row, v = pair
            key = (row["correct"], v["b"] < v["a"], v.get("n"))
            (extras if key in seen else sample).append(pair)
            seen.add(key)
        prompt[kind] = [
            [row["question"], v, row["model_answer"], row["correct_answer"]]
            for row, v in (sample + extras)[:6]
        ]
    return groups, prompt


def _select(groups, proposals, current):
    """Score symbolic rules on learn only. Ties favor an existing rule."""
    # Formatting changes from the creative model should not discard a rule.
    proposals = {re.sub(r"[_\s-]+", " ", k.strip().lower()): v
                 for k, v in proposals.items()}
    updated = current.copy()
    for kind, group in groups.items():
        options = proposals.get(kind, [])
        if isinstance(options, str):
            options = [options]
        if not isinstance(options, list):
            continue
        best_hits = sum(r["correct"] for r, _ in group)
        for expr in options[:5]:
            if not isinstance(expr, str):
                continue
            expr = expr.strip().lower().translate(str.maketrans(
                {"−": "-", "×": "*", "÷": "/", "^": "**"}))
            expr = re.sub(r"\babs\s+\(", "abs(", expr)
            if not re.search(r"\b[abcd]\b", expr):
                continue
            hits = sum(is_correct(_compute(expr, v), r["correct_answer"])
                       for r, v in group)
            # A tie can replace a stochastic LLM reading with a stable formula.
            if hits > best_hits or (hits == best_hits and hits and kind not in updated):
                updated[kind], best_hits = expr, hits
    return updated


def improve(llm: Any, llm_creative: Any, learn: list[dict], check: list[dict],
            max_rounds: int = MAX_ROUNDS) -> tuple[str, list[dict]]:
    """Learn formulas from corrections and keep only validated improvements."""
    start = time.monotonic()
    best, rules, history = INITIAL_INSTRUCTIONS, {}, []
    if not learn or not check or max_rounds <= 0:
        return best, history
    baseline, _ = score(llm, best, check)
    best_score = baseline
    print(f"Baseline check {baseline:.1f}%")
    stale = 0
    for turn in range(1, min(max_rounds, MAX_ROUNDS) + 1):
        # Even if every lookup falls back, one pass needs <= 181 calls.
        if (best_score == 100 or time.monotonic() - start >= 20 * 60 or
                llm.calls() + len(learn) + len(check) + 1 > MAX_CALLS):
            break
        learn_score, rows = score(llm, best, learn)
        groups, examples = _evidence(rows, turn)
        if not groups or learn_score == 100:
            break
        request = {"current_rules": rules, "examples": examples}
        reply = ask(llm_creative, _OPTIMIZER, json.dumps(request, ensure_ascii=False))
        candidate = _select(groups, parse_json(reply), rules)
        proposed = _instructions(candidate) if candidate else best
        changed = candidate != rules
        candidate_score = score(llm, proposed, check)[0] if changed else best_score
        kept = changed and candidate_score > best_score
        if kept:
            best, rules, best_score = proposed, candidate, candidate_score
        stale = 0 if kept else stale + 1
        history.append(dict(round=turn, baseline=baseline, learn_score=learn_score,
                            check_score=candidate_score, kept=kept, best_score=best_score,
                            instructions=proposed, calls=llm.calls()))
        print(f"Round {turn} learn {learn_score:.1f}% check {candidate_score:.1f}% "
              f"kept={kept}, best={best_score:.1f}%")
        if stale >= 2:
            break
    return best, history


# Everything below is provided. No edits are needed.


def load_env_file(path: Path = Path(".env")) -> None:
    """Load the simple KEY=VALUE entries used by this homework."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


class LimitedLLM:
    """A DeepSeek model that counts its calls and tokens.

    After ``limit`` calls it stops calling DeepSeek and returns an empty
    reply, so a loop that runs too long cannot cost a lot of money.
    Use it like the usual model: llm.invoke(messages) or
    llm.with_structured_output(MyClass).invoke(messages).
    """

    def __init__(self, model: Any, limit: int, counter: dict | None = None,
                 structured: bool = False):
        from langchain_core.callbacks import UsageMetadataCallbackHandler

        self._model = model
        self._structured = structured
        self.limit = limit
        self.counter = counter if counter is not None else {
            "calls": 0, "lock": threading.Lock(),
            "usage": UsageMetadataCallbackHandler()}

    def invoke(self, messages: Any, config: dict | None = None, **kwargs: Any):
        from langchain_core.messages import AIMessage

        with self.counter["lock"]:
            self.counter["calls"] += 1
            over = self.counter["calls"] > self.limit
        if over:
            return None if self._structured else AIMessage(content="")
        config = dict(config or {})
        config["callbacks"] = list(config.get("callbacks") or []) + [
            self.counter["usage"]]
        return self._model.invoke(messages, config=config, **kwargs)

    def with_structured_output(self, schema: Any, **kwargs: Any) -> "LimitedLLM":
        inner = self._model.with_structured_output(schema, **kwargs)
        return LimitedLLM(inner, self.limit, self.counter, structured=True)

    def calls(self) -> int:
        return min(self.counter["calls"], self.limit)

    def tokens(self) -> tuple[int, int]:
        meta = self.counter["usage"].usage_metadata.values()
        return (sum(m.get("input_tokens", 0) for m in meta),
                sum(m.get("output_tokens", 0) for m in meta))


def make_llms(limit: int) -> tuple[LimitedLLM, LimitedLLM]:
    """llm (temperature 0) does the work; llm_creative (0.8) rewrites.

    Both share one call counter and one limit.
    """
    from langchain_deepseek import ChatDeepSeek

    kw: dict[str, Any] = dict(model=os.environ.get("HW5_MODEL", MODEL_NAME),
                              timeout=60, max_retries=2)
    if os.environ.get("DEEPSEEK_API_BASE"):
        kw["api_base"] = os.environ["DEEPSEEK_API_BASE"]
    llm = LimitedLLM(ChatDeepSeek(temperature=0, **kw), limit)
    creative = LimitedLLM(ChatDeepSeek(temperature=0.8, **kw), limit, llm.counter)
    return llm, creative


def ask(llm: Any, system: str, user: str) -> str:
    """One call: a system message and a user message; returns the reply text."""
    try:
        reply = llm.invoke([("system", system), ("user", user)])
    except Exception as exc:  # a failed call counts as an empty reply
        print(f"  (model call failed: {str(exc)[:80]})")
        return ""
    return str(getattr(reply, "content", reply) or "")


def parse_json(text: str) -> dict:
    """The first {...} in the text as a dictionary ({} if there is none)."""
    match = re.search(r"\{.*\}", str(text), re.S)
    if not match:
        return {}
    try:
        value = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def to_float(value: Any) -> float | None:
    """12.5, '12.5', '12.5%', '$1,452.4', '(135)' -> a float; else None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "").replace("$", "").replace("%", "")
    negative = text.startswith("(") and text.endswith(")")
    try:
        number = float(text.strip("()"))
    except ValueError:
        return None
    return -number if negative else number


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow,
        ast.USub: operator.neg, ast.UAdd: operator.pos}


def calc(formula: str) -> float | None:
    """A safe calculator: + - * / ** ( ), round() and abs() on numbers.

    calc("(1496.5 - 1202.9) / 1202.9 * 100") -> 24.408...
    Returns None if the formula is not valid.
    """

    def ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            right = ev(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ValueError("power too large")
            return _OPS[type(node.op)](ev(node.left), right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ("round", "abs") and not node.keywords):
            return {"round": round, "abs": abs}[node.func.id](*map(ev, node.args))
        raise ValueError("not allowed")

    try:
        text = re.sub(r"(?<=\d),(?=\d{3})", "", str(formula))  # 1,452.4 -> 1452.4
        return float(ev(ast.parse(text, mode="eval")))
    except Exception:
        return None


def is_correct(model_answer: float | None, correct_answer: float) -> int:
    """1 if within 0.5% of the correct number (or within 0.01), else 0."""
    if model_answer is None:
        return 0
    tolerance = max(0.005 * abs(correct_answer), 0.01)
    return int(abs(model_answer - correct_answer) <= tolerance)


def question_only(item: dict) -> dict:
    """The item without its answer: what answer() is allowed to see."""
    return {"id": item["id"], "report": item["report"], "question": item["question"]}


def score(llm: Any, instructions: str, items: list[dict],
          answer_fn: Any = None) -> tuple[float, list[dict]]:
    """Answer every item (WORKERS at a time); return (accuracy %, rows)."""
    answer_fn = answer_fn or answer

    def one(item: dict) -> float | None:
        try:
            return answer_fn(llm, instructions, question_only(item))
        except Exception as exc:
            print(f"  (answer() failed on {item['id']}: {str(exc)[:80]})")
            return None

    with ThreadPoolExecutor(WORKERS) as pool:
        answers = list(pool.map(one, items))
    rows = []
    for item, model_answer in zip(items, answers):
        rows.append({"id": item["id"], "question": item["question"],
                     "report": item["report"], "model_answer": model_answer,
                     "correct_answer": item["answer"],
                     "correct": is_correct(model_answer, item["answer"])})
    accuracy = 100 * sum(r["correct"] for r in rows) / max(len(rows), 1)
    return accuracy, rows


def mistake_text(row: dict) -> str:
    """One wrong answer as text, ready to paste into an optimizer prompt."""
    return (f"--- {row['id']}\n{row['report']}\n\nQUESTION: {row['question']}\n"
            f"ANALYST ANSWERED: {row['model_answer']}\n"
            f"CORRECT ANSWER: {row['correct_answer']}")


def load_desk(folder: Path) -> dict[str, Any]:
    """The desk's name and its learn, check and test questions."""
    desk = json.loads((folder / "desk.json").read_text(encoding="utf-8"))
    for name in ("learn", "check", "test"):
        desk[name] = json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
    return desk


def write_history(history: Any, path: Path) -> None:
    rows = [h for h in (history or []) if isinstance(h, dict)]
    keys = sorted({k for h in rows for k in h}, key=lambda k: (k == "instructions", k))
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=keys or ["round"])
        writer.writeheader()
        writer.writerows(rows)


def write_results(rows: list[dict], path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "question", "model_answer", "correct_answer", "correct"])
        for r in rows:
            writer.writerow([r["id"], r["question"], r["model_answer"],
                             r["correct_answer"], r["correct"]])


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run FTEC5660 HW5 on one desk")
    parser.add_argument("--desk", required=True, type=Path,
                        help="folder with desk.json, learn.json, check.json, test.json")
    parser.add_argument("--rounds", type=int, default=MAX_ROUNDS,
                        help=f"rounds for improve() (at most {MAX_ROUNDS})")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    load_env_file()                                        # read the API key
    desk = load_desk(args.desk)                            # Step 2
    print(f"Desk: {desk['desk']}  learn {len(desk['learn'])}, "
          f"check {len(desk['check'])}, test {len(desk['test'])}")
    start = time.time()

    llm, creative = make_llms(MAX_CALLS)                   # Step 3: your loop
    instructions, history = improve(llm, creative, desk["learn"], desk["check"],
                                    min(args.rounds, MAX_ROUNDS))
    if not isinstance(instructions, str) or not instructions.strip():
        raise SystemExit("improve() must return the instructions as text")
    t_in, t_out = llm.tokens()
    print(f"improve(): {llm.calls()} model calls, {t_in:,} / {t_out:,} tokens"
          + ("  (call limit reached!)" if llm.calls() >= MAX_CALLS else ""))
    Path("best_instructions.txt").write_text(instructions, encoding="utf-8")
    write_history(history, Path("history.csv"))

    test_llm, _ = make_llms(5 * len(desk["test"]))         # Step 4: the test
    accuracy, rows = score(test_llm, instructions, desk["test"])
    write_results(rows, Path("results.csv"))
    minutes = (time.time() - start) / 60
    print(f"Wrote best_instructions.txt, history.csv, results.csv ({minutes:.1f} min).")
    print(f"Test score: {sum(r['correct'] for r in rows)}/{len(rows)} "
          f"({accuracy:.1f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
