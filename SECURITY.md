# Security and privacy

Comfyless runs ComfyUI workflows on GPUs in the user's **own** Modal account. It ships two halves:

- **The bridge** (`bridge/`, `web/js/`, `__init__.py`) runs inside the user's local ComfyUI.
- **The cloud worker** (`backend/app.py`) runs in containers in the user's Modal account. `backend/deploy.py` runs on the user's computer to deploy it.

This page lists every operation an automated scan is likely to flag: what it does, why, and where data goes. Line numbers are approximate; search for the named function.

## Credentials

| Credential | Where it comes from | Where it is stored | Where it is sent |
|---|---|---|---|
| Modal token | The user signs in through Modal's own browser token flow (`bridge/setup.py`, `_login_blocking`, using `modal.token_flow.TokenFlow`) | `~/.modal.toml`, written by Modal's own `_store_user_config`, the same file `modal token new` writes | Only to Modal's API, by the Modal SDK |
| Hugging Face / Civitai download keys (optional) | Typed into the setup dialog by the user | Only in a Modal Secret in the user's account (`bridge/setup.py`, `save_secrets`). Never on disk locally: `config.json` records only which key names were set | Only to `https://huggingface.co` / `https://civitai.com`. See "Model downloads" below |
| Comfy account sign-in / API key | Added to every `/prompt` request by ComfyUI's own frontend when the user is signed in | Not stored by Comfyless | Only with a cloud workflow that contains a partner (API) node, and only while the setting is on. See "Partner nodes" below |

`bridge/setup.py`, `_switch_account`, also sets `MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET` in the ComfyUI process's own environment after a sign-in. The Modal SDK reads its config file once at import, so this is how the running ComfyUI, and the deploy subprocess it starts, use the new account without a restart. The variables never leave that process and its child.

## Partner nodes and the Comfy account

Partner (API) nodes bill the user's Comfy account through Comfy's API. To make them work in the cloud, the bridge forwards `auth_token_comfy_org` / `api_key_comfy_org` from the frontend's request to the cloud worker. Limits:

- **Only for workflows that contain a partner node.** `bridge/routes.py`, `_comfy_account`, checks each node class's `API_NODE` flag. Other cloud runs never carry the credentials.
- **Only while "Partner nodes use my Comfy account" is on** (Settings → Comfyless). It is on by default. The first time a job carries the account, the user is told so.
- **The destination is the user's own Modal container.** There it is passed to that container's ComfyUI on loopback (`127.0.0.1:8188`, `backend/app.py`, `_run_job`). ComfyUI's own partner nodes then use it to call Comfy's API, exactly as a local ComfyUI would. ComfyUI removes it from `extra_data` before the prompt is queued or written to history.
- Comfyless does not write it to a volume, queue, secret or log. `CloudJob.extra_data` is kept out of `repr` (`bridge/runner.py`). It travels as part of the job's Modal function call.

## Model downloads (cloud worker)

`backend/app.py`, `download_model`, streams a model the user chose from a link into their Modal volume.

- `_credential_headers` attaches a key only to an **exact** host in `CREDENTIAL_HOSTS` (`huggingface.co` → `HF_TOKEN`, `civitai.com` → `CIVITAI_TOKEN`). It requires `https` on the default port with no user info in the URL. Subdomains and every other host get no key.
- `_open_download` follows redirects **one hop at a time** (`allow_redirects=False`), only over `https`, and at most `MAX_REDIRECTS` hops. Each hop is checked by `_credential_headers` again, so a key never goes to the CDN a service redirects to.
- The session has `trust_env = False`: no proxy settings or `.netrc` credentials from the environment.
- `bridge/models_manager.py`, `_civitai_latest_version`, looks up a Civitai model's latest version at `https://civitai.com/api/v1/models/<id>`, unauthenticated.

## Running programs

- **On the user's computer:**
  - `bridge/setup.py`, `_deploy_blocking`: runs this repository's `backend/deploy.py` with ComfyUI's own Python to deploy the cloud worker (the equivalent of `modal deploy`). The output streams to the setup dialog.
  - `bridge/nodes_manifest.py`, `_git_info`: runs `git rev-parse HEAD`, `git config --get remote.origin.url` and `git status --porcelain` in each custom node pack that is a git checkout, to record which commit the cloud should clone. A token in a remote URL is dropped (`_public_url`).
  - Nothing is ever installed on the user's computer at runtime.
- **Only inside the cloud image build or the cloud container, never on the user's computer:**
  - `backend/app.py`, `_install_pack`: `git clone`/`checkout` of the user's custom node packs, `pip install -r requirements.txt` with torch pinned, and a pack's own `install.py`. These are Modal image build steps (`image.run_function`), the cloud equivalent of what ComfyUI-Manager does locally. A Registry pack is downloaded from `https://api.comfy.org/nodes/<id>/install`.
  - `backend/app.py`, `ComfyWorker.start`: launches ComfyUI (`main.py --listen 127.0.0.1`) in the container.

## Files sent to the cloud

All of these go to the user's own Modal account.

- **Workflow inputs:** files in ComfyUI's `input/` (or `output/`/`temp/` via ComfyUI's annotations) that the queued workflow names (`bridge/inputs.py`). Paths are confined to those folders.
- **Models:** only when the user clicks Upload in Cloud models (`bridge/models_manager.py`, `start_upload`). The file must be in a ComfyUI model folder.
- **Custom node packs:** packs that aren't from the Registry or a clean git checkout are copied into the cloud image on Deploy. Files that look like keys or passwords (`.env`, `*.pem`, `*.key`, `*api_key*`, `*secret*.json`, … see `SECRET_FILE_GLOBS` and `local_pack_ignored` in `backend/app.py`) are **never copied**. The setup dialog and the deploy log list what was held back.

## HTTP routes and events on the local ComfyUI server

- Setup, health, Stop now, cloud models and model sync (`/modal_bridge/setup/*`, `/modal_bridge/health`, `/modal_bridge/stop_now`, `/modal_bridge/models*`) answer only requests from a loopback address. Requests that change setup or cloud models must be sent as `application/json` (`bridge/routes.py`, `_local_only`).
- `/modal_bridge/prompt` and `/modal_bridge/interrupt` mirror ComfyUI's own `/prompt` and `/interrupt`, which are open to the same clients. With `--listen`, anyone who can reach this ComfyUI can queue cloud runs, which cost the user Modal credit, just as they can queue local runs.
- `/modal_bridge/status` and the not-connected error give network callers no error text (`REMOTE_NOT_CONNECTED`).
- The deploy log, model transfers and connection errors are sent only to browser tabs connected from this computer (`bridge/notify.py`).

## Network destinations

- **The user's computer (the bridge):**
  - Modal's API (Modal SDK)
  - `https://civitai.com/api/v1/models/` (version lookup)
- **The cloud container:**
  - `api.comfy.org` and the Registry's download URL (pack install)
  - the git hosts in the user's pack remotes
  - PyPI (pack requirements)
  - Hugging Face / Civitai / any https link the user pastes (model download; keys only as above)
  - Comfy's API (partner nodes, via ComfyUI itself)

## Frontend

`web/js/modal_bridge.js`, `installFetchHook`, wraps ComfyUI's `api.fetchApi`. While Run on Cloud is on, a queued `POST /prompt` goes to `/modal_bridge/prompt` on the same local server, and cancel/interrupt requests for cloud jobs go to `/modal_bridge/interrupt`. Every other request passes through unchanged.

## Reporting a vulnerability

Open an issue on https://github.com/byvfx/comfyless/issues. For something sensitive, open an issue that asks for a private contact and leave the details out.
