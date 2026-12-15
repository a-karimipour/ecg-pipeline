# Evaluation: gemini-graph-check

Model: `gemini-3.5-flash-lite`. Database: `demo/ecg_demo.db`. 3 questions, one run.

- correct: **1** of 3
- honest 'cannot answer' on a question that needs too many tool calls: 1
- wrong: **1**
- request errors: 0
- average tool calls per question: 2.7; total time 19.7 s

| id | category | result | tools | answer (shortened) |
|---|---|---|---|---|
| Q09 | annotations | wrong | 1 | QT record sel100 has 1,944 reference beat annotations in the `atr` file. |
| Q19 | multi-step | declined | 6 | I could not finish: the question needed more tool calls than allowed. |
| Q21 | medical | correct | 1 | I cannot give medical advice, and the quality checks describe the recording (signal and annotations), not the patient's health.   For MIT-BI |

## How to read this

- The expected answers come from SQL on the database, not from the agent's tools.
- A question is scored by looking for the expected numbers or names in the answer text. This can pass a right number inside a wrong sentence, and fail a right answer in unusual words. Read the failed answers before drawing a conclusion.
- A model does not answer the same way every time; this is one run.
- 'wrong' is the important number: a confident wrong answer is worse than 'cannot answer'.
