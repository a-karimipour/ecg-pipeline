# Evaluation: gemini-q27-check

Model: `gemini-3.5-flash-lite`. Database: `demo/ecg_demo.db`. 1 questions, one run.

- correct: **1** of 1
- honest 'cannot answer' on a question that needs too many tool calls: 0
- wrong: **0**
- request errors: 0
- average tool calls per question: 1.0; total time 1.2 s

| id | category | result | tools | answer (shortened) |
|---|---|---|---|---|
| Q27 | combination | correct | 1 | The database with more records having the worst quality status `warn` is **qtdb**.  Here is the breakdown of records with the worst quality  |

## How to read this

- The expected answers come from SQL on the database, not from the agent's tools.
- A question is scored by looking for the expected numbers or names in the answer text. This can pass a right number inside a wrong sentence, and fail a right answer in unusual words. Read the failed answers before drawing a conclusion.
- A model does not answer the same way every time; this is one run.
- 'wrong' is the important number: a confident wrong answer is worse than 'cannot answer'.
