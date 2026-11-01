# DR-10 PHC insurance update: documentation

| Document | For |
|---|---|
| [how_it_works.md](how_it_works.md) | The start-to-end explanation: the commands, every check, every table, every trigger, the config file |
| [ocr_validation.md](ocr_validation.md) | How the OCR reading is validated, where it shows, and every status |
| [validation_checks.md](validation_checks.md) | The five checks: what each reads from the extraction JSON, with nine example files and a script to try them |
| [architecture.md](architecture.md) | How the pieces fit, folder map, data flow, safety design |
| [runbook.md](runbook.md) | Running the three commands and the scheduled pipeline, deploying the app, troubleshooting |
| [llm_guide.md](llm_guide.md) | Which LLM is called, how it is reached (no key in the project), what it is asked, and the usage budget |
| [adapter_swap_guide.md](adapter_swap_guide.md) | Replacing the simulated FMS / mailbox with real connectors |
| [threshold_guide.md](threshold_guide.md) | Changing settings in `config.yml` without code changes |
| [assumptions_and_limits.md](assumptions_and_limits.md) | Assumptions, what was measured, known limitations |

How to run it (locally and on Databricks) is in [../how-to-run/](../how-to-run/). The plan (ticket list INS-1 to INS-11, data requirements, data profile) is in [../plan/](../plan/). All settings are in `config.yml` at the project root.
