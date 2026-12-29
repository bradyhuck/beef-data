# beef-data

Public USDA beef data for the Beef Center page on empoweragtrading.com. Public data only. Nothing in this repo is a recommendation to buy or sell anything. Never put client information, keys or passwords in this repo.

## Layout
- `beef_data/build_beef_data.py` pulls the USDA afternoon boxed beef report (LM_XB403) back to the start of the USDA series and writes `data/beef/beef_daily.json` and `data/beef/beef_status.json`.
- `beef_data/build_packer_data.py` builds the weekly packer margin estimate and writes `data/beef/packer_weekly.json`.
- `beef_data/common.py` shared helpers.
- `.github/workflows/beef-data.yml` runs the boxed beef job Monday to Friday after the report posts.
- `.github/workflows/packer-data.yml` runs the packer margin job Monday and Tuesday evenings.

## Setup (once)
1. Settings, Secrets and variables, Actions: add a repository secret named `MARS_API_KEY` (the packer margin job needs it for the NW_LS441 drop credit). Never paste the key anywhere else.
2. Settings, Actions, General, Workflow permissions: Read and write.
3. Actions tab, "Update boxed beef data", Run workflow, backfill = true (first run only).
4. Actions tab, "Update packer margin data", Run workflow.
