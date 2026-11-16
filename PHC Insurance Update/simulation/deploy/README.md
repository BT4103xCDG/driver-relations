# Deploying the demo app on Databricks

The demo app is the simulation app: the officer review app plus the Emails page and the Next day / Next week buttons. It keeps the whole simulated world (mock FMS, mailbox, cases) on the app's own disk, so it needs no SQL warehouse and no Delta tables. A restart wipes that disk; the first visitor after one waits about two minutes while `DR10_SIM_AUTOSTART` rebuilds the scenario (10 days from 2026-10-25, seed 3, with the 9 test documents).

For the production setup (notebooks writing Delta tables, the officer app reading them) see `docs/how-to-run/databricks.md`; for what to remove after handover see `docs/handover/going_live.md`.

1. Make an upload copy of `Common/` and `PHC Insurance Update/` (for example with `git archive`), plus the test pack in `PHC Insurance Update/Data/Mock PHC Insurance Test Pack/`.
2. In the copy: `cp -R Common/cdg_common "PHC Insurance Update/src/cdg_common"`, then copy `simulation/deploy/app.yaml` and `simulation/deploy/requirements.txt` over `PHC Insurance Update/app.yaml` and `requirements.txt`.
3. Upload it: `databricks workspace import-dir <copy> /Users/<you>/<folder>`.
4. Create the app (the workspace allows 3 apps in total) and deploy: `databricks apps create <app>`, then `databricks apps deploy <app> --source-code-path "/Workspace/Users/<you>/<folder>/PHC Insurance Update"`.
5. Open the app's URL. The first load builds the scenario; after that it behaves like the local demo (`streamlit run simulation/app/main.py`).
