# Deploying the demo app on Databricks

The demo app is the simulation app: the officer review app and the Emails page, in two worlds, **Live** (today, only today can be changed) and **Simulation** (any day, changeable, with Next day / Next week and Restart simulation). It keeps everything (mock FMS, mailbox, cases) on the app's own disk, so it needs no SQL warehouse and no Delta tables. When the app starts it simulates the history from 25 Oct 2026 to today once (about a minute) before the pages open. A redeploy keeps the app's disk, so Live keeps what officers did, unless the code changed: then Live starts again from the new history. Stopping and starting the app wipes the disk.

For the production setup (notebooks writing Delta tables, the officer app reading them) see `docs/how-to-run/databricks.md`; for what to remove after handover see `docs/handover/going_live.md`.

1. Make an upload copy of `Common/` and `PHC Insurance Update/` (for example with `git archive`), plus the test pack in `PHC Insurance Update/Data/Mock PHC Insurance Test Pack/`.
2. In the copy: `cp -R Common/cdg_common "PHC Insurance Update/src/cdg_common"`, then copy `simulation/deploy/app.yaml` and `simulation/deploy/requirements.txt` over `PHC Insurance Update/app.yaml` and `requirements.txt`.
3. Upload it: `databricks workspace import-dir <copy> /Users/<you>/<folder>`.
4. Create the app (the workspace allows 3 apps in total) and deploy: `databricks apps create <app>`, then `databricks apps deploy <app> --source-code-path "/Workspace/Users/<you>/<folder>/PHC Insurance Update"`.
5. Open the app's URL. It behaves like the local demo (`streamlit run simulation/app/main.py`).
