# FTEC5660 Homework 5 · A self-improving equity analyst

## Homework 5 solution

### How the analyst learns

![Learning loop from the plain prompt through formula selection and validation to a single held-out test](figures/loop.svg)

I score the plain analyst on **check** to set a baseline. In each round I run the best instructions on **learn**. For each question kind, I show the optimizer up to six examples containing the question, raw table values, prediction and target. I sample mistakes first, vary direction and time span, and include successes to guard against regressions. The optimizer proposes up to five formulas per kind. I count correct answers on all readable learning rows of that kind. A formula can tie the initial analyst and replace a model call, but an existing formula wins ties. I keep the combined rewrite only if **check accuracy strictly increases**. I stop at a perfect check or learn score, two rounds without improvement, five rounds, or when the next round would exceed the call budget or start after 20 minutes. To answer a question, the analyst matches row labels and years, substitutes the numbers into the learned formula and calls `calc()`. If the lookup is ambiguous or no usable formula exists, including at baseline, it asks DeepSeek for a numerical expression and evaluates it with the same calculator.

**Optimizer prompt excerpt** ([full prompt and selection logic](hw5.py))

> Infer each kind independently. Think about units, signs on declines, reference base, time span and compounding. Include competing interpretations where appropriate, even if one looks more likely.

### Public results

![Check accuracy rose from 55 percent at baseline to 100 percent in the first round](figures/check.svg)

The initial analyst answered 46 of 80 learning questions correctly (57.5%) and scored 55/100 on check. The first rewrite gained **45 percentage points** on check and reached the stopping condition. The frozen instructions scored **100/100 on test**. The run took 1.8 minutes. Of the 181 model calls in `improve()`, 100 scored the baseline, 80 diagnosed learning examples and one proposed formulas. The learned rules covered every check and test question, so those passes required no further model calls.

The [round history](history.csv) records the baseline and candidate together. The [test predictions](results.csv) include the desk answer and correctness flag for each item. Check guided selection, so the held-out test is the better measure of performance on Harbour. Neither score estimates accuracy on a different desk.

### What the analyst learned

The [final instructions](best_instructions.txt) contain the six formulas below. For a time series, `a` and `b` are the earlier and later values, and `n` counts elapsed years. For a share, `c` and `d` are the corresponding totals. For a ratio, `a` and `b` follow the order of the two named rows in the same year.

| Question | Learned expression | Interpretation at Harbour | Test |
| --- | --- | --- | ---: |
| Change | `((b-a)/a)*100` | Signed percentage change from the starting value | 25/25 |
| Growth | `((b/a)**(1/n)-1)*100` | Compound annual growth rate in percent | 20/20 |
| Share | `(b/d-a/c)*100` | Later share minus earlier share in percentage points | 20/20 |
| By how much | `abs(b-a)` | Magnitude in table units, including for a decrease | 15/15 |
| Average | `(a+b)/2` | Arithmetic mean of the two observations | 10/10 |
| Ratio | `a/b` | Direct quotient on a scale where equal values give 1 | 10/10 |

**Why the time scale matters.** On T084, the beginning balance of unrecognized tax benefits rose from 7,687 in 2017 to 10,321 in 2019. Total growth was 34.2656%. The analyst counted two intervals and calculated `((10321/7687)**(1/2)-1)*100`, giving 15.87305265%. Harbour's answer was 15.8731%. Counting three year labels as three intervals would understate the rate. The distinction matters even when the lookup is perfect.

**Why the sign matters.** On T003, interest income fell from 1,826 to 1,737. The phrase “by how much” called for a positive 89. On T100, drydocking fell as a share of the combined balance. The analyst kept the sign and returned −4.955046 percentage points. No rounding step appears in the rules. I found no formula, sign or precision error under the supplied scoring tolerance. A zero starting value would still make the change and growth formulas undefined, and the fallback model would have to handle that case.

**What the examples cannot establish.** All 80 learning questions had positive input values. For example, dividing a change by the starting value or by its absolute value gives identical learning predictions here. The public score cannot tell me how Harbour treats a negative base. I would request a worked example of a loss narrowing before applying that rule to earnings below zero.

### Error analysis

**Original test.** All 100 rows in [results.csv](results.csv) passed. I checked whether the tolerance hid a mistake by comparing each prediction with the target at four decimal places. All 100 matched. T084 had the largest absolute gap, approximately 0.00004735 percentage points. Its full-precision answer rounds to the desk value, so rounding intermediate values would add risk without fixing an error.

**A failure I could reproduce.** The original T078 asked how much cash equivalents decreased from 10.8 to 7.2. The CSV shows `3.6000000000000005` because binary floating point cannot represent both inputs exactly. That passes the grader but looks misleading in a client report. I would display 3.6 and retain full precision for scoring. In a separate copy I changed only the decimal separators to commas. The original parser stripped the commas as thousands separators, read 108 and 72, and returned **36**. Both inputs were valid numbers, so the fallback never ran. I added a check for decimal commas with one or two trailing digits. The same modified example now returns 3.6. A single value like `1,234` remains ambiguous across locales and follows the course convention of 1234. This extra test is excluded from the reported score.

**Verification after the run.** I also normalized capitalization, word separators in question kinds and common mathematical symbols in optimizer replies. With the saved instructions, the revised code recovered the same table values across all 280 public questions and reproduced every recorded test prediction offline. The chart, history and call count are from the original DeepSeek run.

### Task 3 · Guidelines for working with AI

The most useful moment in this exercise came after the score reached 100%. Changing the decimal separators in one table made a correct answer ten times too large. The formula was still right. I had been checking how the analyst calculated the answer and taking for granted what it read. That experience gave me a new habit to practice. Before accepting a result, I want to change one detail that should leave the answer unchanged and see whether it does.

**Decide what would count as a good answer before asking.** If someone asks how revenue changed, I would first write down the units I expect and the decision the number will support. A manager planning a cash budget might need a dollar amount. An analyst comparing companies of different sizes might need a rate. Both calculations can be accurate, and only one may answer the decision maker’s question. When the intended use is unclear, I would ask the person who will act on the result.

**Keep one calculation for myself.** Before reading a model’s explanation, I would estimate the sign and scale of the answer, then work through one row by hand. For example, a share rising from 20% to 25% goes up by 5 percentage points or 25% relative to its starting level. If I can explain why both numbers are possible, I can challenge a confident answer and recognize when I have asked an ambiguous question. I would give the model the repetitive work of checking the other rows.

**Give a proposed improvement a chance to fail.** I would save the earlier version and test the new rule on examples I did not use to write it. I would deliberately include a decline, a small denominator and a table with years in reverse order. In a real research workflow I would also inspect which answers became wrong. A higher overall score could still conceal a new error in the one figure that drives a recommendation.

**Give the next person a way to challenge the answer.** Before sharing a figure, I want to be able to show a colleague the source cells, formula and units. If two rows have the same label, I would flag the ambiguity and ask a reviewer to resolve it before publication. My own test of whether AI is helping me learn is whether, a week later, I can explain the calculation, spot a counterexample and change my mind without reopening the chat.

### Reproduce the run

Use Python 3.10 or newer from the repository root. Set `DEEPSEEK_API_KEY` locally in the environment or in an untracked `.env` file. Running the command uses DeepSeek credit and overwrites the three output files. The creative optimizer can produce different rewrites on another run.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python hw5.py --desk public_desk
```

The course runner supplies both instances of `deepseek-v4-flash`. Each answer uses at most one model call. For the supplied split sizes, the worst-case call count in `improve()` is `100 + 5 * (80 + 1 + 100) = 1005`. The loop checks elapsed time before starting a round and starts no further rounds after 20 minutes.

### Data credit

The tables and notes come from [TAT-QA](https://github.com/NExTplusplus/TAT-QA) (Zhu et al., ACL 2021), licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The course supplied the questions, desk answers and [starter code](https://github.com/BINH2702/FTEC5660-HW5).
