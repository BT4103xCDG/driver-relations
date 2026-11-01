# Swapping simulated systems for real ones

Pipelines depend only on the interfaces in `cdg_common/adapters/base.py`: `FmsInsClient` (the report is `get_expiry_report`) and `Mailbox`. The LLM is not an adapter: configure providers in `cdg_common/llm.py`.
1. Implement the interface (one class per system). `FmsInsClient.update_insurance` must still refuse writes without an officer `approval_id`.
2. Register it in `cdg_common/adapters/registry.py`.
3. Select it in `dr10/context.py` (the only place that imports simulation classes).
4. Run `tests/test_architecture.py` (no pipeline module may import `dr10.sim`) and the contract tests in `test_fms_sim.py` / `test_mailbox.py` against the new class. The setup phase (`synthesise_mock_data`) is for the simulation only; a real FMS and mailbox need no setup.
Credentials come from a Databricks secret scope, never from code or tables.
