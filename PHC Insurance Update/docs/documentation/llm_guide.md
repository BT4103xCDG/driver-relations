# The LLM: what is called, how it is reached, and how usage is kept in check

Only `Shared/Common/cdg_common/llm.py` talks to a model; its settings are the `llm:` section of `config.yml`. **The model is the Databricks Foundation Model endpoint of the workspace. Claude / Anthropic is never used.**

| | |
|---|---|
| Model | endpoint `databricks-meta-llama-3-3-70b-instruct` (`llm.endpoint`; `$CDG_DATABRICKS_MODEL` overrides it), called over REST at `<workspace>/serving-endpoints/<endpoint>/invocations` in the OpenAI chat format, temperature 0, no `response_format` (the prompt asks for json and the parser is tolerant) |
| Credentials | none in the project. The Databricks SDK's default authentication is used: on a cluster or serverless notebook the runtime's own identity (nothing to set up; verified on serverless), on a laptop the Databricks login (`databricks auth login`; set `DATABRICKS_CONFIG_PROFILE` if the profile is not the default; the token is fetched fresh for each call and never stored). A fallback calls the Databricks CLI, and a PAT can be supplied as the secrets `databricks_token` and `databricks_host`. The note on `EXTRACTION_FAILED` documents say which of these failed. |
| Cost | pay-per-token on paid workspaces; check the workspace's own limits and bill. |
| Our own budget | `llm.budget` in `config.yml`: 30 requests / minute, 20,000 tokens / minute (a sliding 60 s window; the client waits), 2,000 requests / day, 1,000,000 tokens / day (counted in `<root>/llm_usage.json` so a restart does not reset it). A call that would exceed the day budget, or is larger than the minute budget, is **not sent**. Token estimates are deliberately high and replaced by the real usage afterwards. |
| If it fails | a 429 or error is raised as `LlmUnavailable` with the reason; the document is flagged `EXTRACTION_FAILED`, an officer reads it, and the next daily run reads it again once the model answers. Never a guess. |
| Call 1: fields | OCR markdown (first `llm_max_chars` = 3,500 characters) -> json with the insurance fields. Only COI / cover-note documents; `OTHER` is never sent. About 1,000 tokens each. |
| Call 2: summary | After the five checks, ONE call per document, only when something failed: the failed checks (id, name, severity, reason) -> 2-3 plain sentences; the hard / soft counts are added by the code. About 300 tokens. It never changes the route. |
| Measured | the 9 test documents: about 8 field calls and a few summaries, about 12K tokens, about 90 seconds. Across this project's live runs (about 100 calls) every call that was sent was answered; the only failures were runs started without a Databricks login. Only a laptop with the CLI login has been tried, not yet a cluster. |
