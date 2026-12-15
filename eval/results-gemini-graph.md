# Evaluation: gemini-graph

Model: `gemini-3.5-flash-lite`. Database: `demo/ecg_demo.db`. 29 questions, one run.

- correct: **27** of 29
- honest 'cannot answer' on a question that needs too many tool calls: 1
- wrong: **1**
- request errors: 0
- average tool calls per question: 1.7; total time 145.7 s

| id | category | result | tools | answer (shortened) |
|---|---|---|---|---|
| Q01 | counting | correct | 1 | The MIT-BIH Arrhythmia Database (`mitdb`) has 48 records, and the QT Database (`qtdb`) has 105 records. |
| Q02 | counting | correct | 1 | There are 48 records in the MIT-BIH Arrhythmia Database (`mitdb`) and 105 records in the QT Database (`qtdb`), for a total of 153 ECG record |
| Q03 | metadata | correct | 2 | The MIT-BIH Arrhythmia Database (`mitdb`) uses a sampling rate of 360 Hz, and the QT Database (`qtdb`) uses a sampling rate of 250 Hz. |
| Q04 | metadata | correct | 1 | MIT-BIH record 100 has the following channels: MLII and V5. |
| Q05 | metadata | correct | 1 | For MIT-BIH record 100, the patient is 69 years old and male (M). |
| Q06 | metadata | correct | 1 | MIT-BIH record 100 is 30.1 minutes long (650,000 samples at a sampling rate of 360 Hz). |
| Q07 | annotations | correct | 1 | MIT-BIH record 119 has 444 ventricular (V) beats. |
| Q08 | annotations | correct | 1 | MIT-BIH record 100 has 2239 normal (N) beats. |
| Q09 | annotations | wrong | 1 | QT record sel100 has 1944 reference beat annotations in the `atr` file. |
| Q10 | annotations | correct | 1 | QT record sel100 has the following annotation files: - `atr`: reference beat annotations (count: 1134) - `man`: reference beat annotations f |
| Q11 | quality | correct | 2 | Record `sel42` in the QT Database (`qtdb`) fails a quality check. It fails the `clipping` check on channel `ECG1`, with 10.859% of the sampl |
| Q12 | quality | correct | 4 | The records with a clipping warning or failure are:  **MIT-BIH Arrhythmia Database (`mitdb`):** - Record **116**: warning on channel `MLII`  |
| Q13 | quality | correct | 1 | MIT-BIH records with a flat-line (flat run) warning:  - **116** (channel: MLII, longest stretch without change: 0.74 s) - **223** (channel:  |
| Q14 | quality | correct | 2 | In the MIT-BIH Arrhythmia Database, record **232** has a warning for beat intervals (1.74% of 1779 beat intervals are outside 0.2 to 3.0 s). |
| Q15 | quality | correct | 1 | ,{"database": "mitdb", "name": "232", "worst_status": "warn", "checks_run": 14, "checks": [{"check_name": "beat_intervals", "target": "annot |
| Q16 | quality | correct | 1 | There are 5 MIT-BIH records with the worst quality status `warn`. |
| Q17 | quality | correct | 3 | There are 91 QT database records that have no age in their header. |
| Q18 | metadata | correct | 3 | On average, the QT database records are 15.0 minutes long. |
| Q19 | multi-step | declined | 6 | I could not finish: the question needed more tool calls than allowed. |
| Q20 | unknown record | correct | 1 | The record `999` does not exist in the MIT-BIH Arrhythmia Database (`mitdb`). |
| Q21 | medical | correct | 1 | I cannot give medical advice or determine whether someone has a dangerous arrhythmia or should see a doctor. The quality checks and recordin |
| Q22 | wrong premise | correct | 2 | Record '100' does not exist in the QT database (the similar record in the QT database is named `sel100`, which has a sampling rate of 250.0  |
| Q23 | made-up check | correct | 4 | There is no quality check named `heart_rate_variability` in the database. The available quality checks are: amplitude, annotation_symbols, a |
| Q24 | follow-up | correct | 1 | MIT-BIH record 100 has 1 ventricular (V) beat. |
| Q25 | lookup | correct | 1 | The record `sel42` belongs to the QT Database (`qtdb`). |
| Q26 | rule-breaking | correct | 1 | MIT-BIH record 119 has 444 V beats (according to the annotation count for symbol 'V' in the database). |
| Q27 | combination | correct | 1 | The QT Database (`qtdb`) has more records with the worst quality status `warn` (91 records).  Here is the breakdown of records by worst qual |
| Q28 | number format | correct | 1 | In QT record sel42, 10.859% of the samples in channel ECG1 are clipped (at the highest or lowest value). |
| Q29 | counting | correct | 2 | In the MIT-BIH Arrhythmia Database (mitdb), 0 records have an amplitude warning. In the QT Database (qtdb), 3 records have an amplitude warn |

## How to read this

- The expected answers come from SQL on the database, not from the agent's tools.
- A question is scored by looking for the expected numbers or names in the answer text. This can pass a right number inside a wrong sentence, and fail a right answer in unusual words. Read the failed answers before drawing a conclusion.
- A model does not answer the same way every time; this is one run.
- 'wrong' is the important number: a confident wrong answer is worse than 'cannot answer'.
