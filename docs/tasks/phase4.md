# Phase 4: Review GUI — Tasks

Phase goal (from `docs/design.md`): a reviewer can take a transcript from unreviewed to signed off, and the exported clean transcript reflects every decision.

The review logic is library code (`otus.review`) and is built and tested first, with no GUI (P4-00). The GUI is a thin layer over it and over `otus run` (P4-01 onwards). Do the tasks in order; finish one, run all checks, summarize, and stop.

---

## Decisions

The design doc was silent or had an open question on each item below. Tasks that depend on an open item must not start until the project owner records a decision here. Do not choose an answer yourself.

### Resolved

| ID | Question | Decision | Affects |
| --- | --- | --- | --- |
| D26 | **What form the GUI takes (Dec 3, 2026).** A browser-based local web app needs a TCP port, which hard rule 4 forbids even on loopback. | A native window on the lab workstation, built from the HTML mockup (`docs/mockups/ui.html`). JavaScript calls the Python library directly through the window toolkit's bridge; there is no HTTP server and no socket of any kind. Toolkit (P4-02 spike, Dec 3, 2026): **PyQt6 with Qt WebEngine and QWebChannel**, used directly. `pywebview` was rejected: its JavaScript bridge needs `eval` (`new Function`), and it starts a localhost HTTP server for any page address that is not a `file://` URL, even with `http_server=False`. With PyQt6 the page loads from `file://` under a policy that allows only our own scripts and Qt's bridge script (no inline script, no `eval`, no network); on macOS no TCP or UDP socket was seen in the GUI or web engine process over the window's life. The PyQt6 Linux wheels need glibc 2.34 or later (the lab's Ubuntu has 2.39). Users who work only over SSH use the CLI. "Native desktop app" leaves "Deferred to later versions". | P4-01, design doc |
| D27 | **Running on a GPU workstation over SSH (Dec 3, 2026).** Many lab workstations have no large GPU; researchers reach a GPU workstation over SSH, and both share one mounted file system. | Allowed. Only commands and file paths cross SSH (file names contain no PHI, see design → Privacy); interview data stays on the shared file system. Every workstation mounts it at the same path, so no path mapping. Authentication is by SSH key only: ssh runs with `BatchMode=yes` and never prompts; unknown host keys are refused, not auto-accepted. Two jobs on one GPU is handled by issue #7, not here. | P4-01, P4-03, design doc |
| D28 | **How the GUI runs the pipeline.** | The GUI never calls `run_job` in its own process. It starts `otus run` as a subprocess (prefixed with `ssh <host>` for D27) and follows progress by reading the job's `run-*.jsonl` log and per-file `status.json` from the output directory. Local and remote runs therefore look the same to the GUI, and model memory stays out of the GUI process. | P4-01, P4-03 |
| D29 | **Where review decisions live.** The redaction layer is a `detect_phi` stage artifact; a rerun of that stage (changed config or prompt) overwrites it. | A separate file, `<file_dir>/review.<mode>.json` (a `RedactionLayer`), created from the `detect_phi` layer the first time a transcript is opened for review. It records the SHA-256 of the `detect_phi` layer it started from. If that layer later changes, the review is marked stale and the GUI must ask before starting over; the old review file is kept as `review.<mode>.<timestamp>.json`. Decisions are not carried over to new spans (later work). | P4-00 |
| D30 | **What the reviewed clean transcript redacts.** `render_clean` uses entity action and the confidence threshold and ignores review status. | Approved and manual spans are replaced by their tags; rejected spans are left as written; still-proposed spans fall back to today's rule (action `redact` and confidence ≥ `deid.redaction_threshold`). An approved flagged edge case is redacted. `render_clean` itself is unchanged; a new `render_reviewed_clean` is added. | P4-00 |
| D31 | **Review state transitions and sign-off.** | Automatic: unreviewed → in progress at the first decision; in progress → complete when no span is still proposed; back to in progress if a decision is undone. Sign-off is an explicit action, allowed only when complete; a signed-off layer refuses changes until it is reopened (an explicit, audited action that returns it to in progress). Sign-off writes the reviewed exports (P4-00 scope). Enforcing who may sign off stays deferred. | P4-00 |
| D32 | **Audit trail and span changes not covered by the current model.** `AuditEvent` requires a span ID and records only status before/after, so sign-off, reopen and type changes cannot be recorded. | `RedactionLayer.schema_version` goes to 2: `AuditEvent.span_id` becomes optional (empty for whole-transcript events); `AuditAction` gains `retyped`, `signed_off` and `reopened`; `AuditEvent` gains optional `type_before`/`type_after`. Version 1 files still load. Audit events never hold transcript text. | P4-00 |
| D33 | **Manual spans.** | A manual span has `sources: [manual]`, `status: manual`, confidence 1.0. Its tag reuses the tag of an existing span with the same entity type and normalized surface, else takes the next free index. It may not overlap a span that is not rejected (the GUI turns that gesture into a retype + approve of the existing span, as in the mockup). Removing a manual span sets it to rejected, so the audit trail stays complete. | P4-00 |
| D34 | **Retyping a span.** | Applies to one span. The new type must be in `deid.entity_types`; its tag is reassigned by the D33 rule. The span is approved at the same time. | P4-00 |
| D35 | **Bulk actions "by name".** | All spans sharing a tag (tags are already indexed per entity type by normalized surface) are approved or rejected together, as one audit event per span. Bulk by confidence threshold stays optional and is not built. | P4-00 |
| D36 | **Reviewer identity.** Single user, no authentication. | The OS login name (`getpass.getuser()`), recorded on spans and audit events. | P4-00 |
| D37 | **Hand edits to the text, and storing corrections as labeled data.** Both are in the phase 4 milestone; the mockup has neither. | Both come after the first working GUI, as their own tasks. Until then the review file itself is the record of every approval, rejection and manual addition. | phase 4 order |
| D38 | **Recall gate.** The design's metrics table says 100% recall on names "gates the move to the review GUI"; the full evaluation set and regression suite (P3-08, P3-09) are not done. | Build the GUI now; the gate applies to using it on real interviews, not to building it. | design doc |
| D39 | **Processing one file as well as a folder (Dec 3, 2026).** The pipeline only takes `data.input_dir` and searches it recursively. | A new optional `data.files: list[Path]` (paths relative to `input_dir`, or absolute paths inside it). When set, discovery takes only those files (each must exist, sit under `input_dir` and have an allowed extension) and hashes nothing else. A one-off file runs with `input_dir` set to its folder and `files` set to its name, so exports still mirror the folder structure. `JobConfig.schema_version` goes to 7. Also a `--file` CLI flag (repeatable) whose relative paths resolve against the current folder, as shell paths do (Dec 3, 2026). | P4-01 |
| D40 | **A jobs home screen (Dec 3, 2026).** | The GUI opens on a list of jobs found under its default and remembered output folders (D43), each with its files, pipeline status and review state, read from the manifest, `status.json` and review files. No new state is stored for it. | P4-02 |
| D41 | **Job options in the GUI (Dec 3, 2026).** | The form shows transcript mode, where to run (this machine or the GPU host) and the stages to run, as From and To selectors writing `stages.start` and `stages.end` (default the full run; Dec 4, 2026); "rerun deidentification" is an action on an existing job. Entity types can be edited per job: name, description, tag and action, with NER labels under Advanced. Everything else is the job's YAML under Advanced, validated before the job starts. Edits apply to that job's config only (saving them as reusable presets stays deferred). Changing entity types on an existing job reruns `detect_phi`, which marks any review stale (D29). | P4-03 |
| D42 | **Model check and download in the GUI (Dec 3, 2026).** Once issue #7 picks models per machine, the models a job needs are only known from its config and the machine it runs on. | Before a run, the GUI runs `otus models check --config <job>` on the machine that will run it (over SSH for the GPU host) and enables Run only when it passes. If models are missing, a Download button runs `otus models download --config <job>` there. Both are subprocesses, like runs (D28). Download needs a network connection; the GUI says so when it fails. | P4-03 |
| D43 | **Where GUI jobs and settings live (Dec 3, 2026).** Home folders are not shared between workstations; the shared file system is something like `/scratch/<user>`. Other organizations will lay this out differently, and users have no sudo. | Two YAML files on the lab workstation, neither needing sudo: a **site file**, written once by the install (`$OTUS_SITE_CONFIG`, else `$XDG_CONFIG_HOME/otus/site.yaml`, usually `~/.config/otus/site.yaml`), and the user's own `gui.yaml` beside it, which overrides any site value and is the only file the settings page edits. They hold: the default output folder (e.g. `/scratch/$USER/otus`), which new jobs start with; each job may choose its own output folder (Dec 4, 2026), and the GUI adds every folder a job was created in to `output_dirs` in `gui.yaml` so the jobs list finds it; the base job config new jobs start from (the data owners' entity types; if unset, the provisional entity types (D10) with every other field at its default, which is what `examples/job.yaml` holds); and the GPU hosts. Hosts are a list (one host for now), each with its SSH name, the command that runs otus there, and its `cache_dir` (D44). `$VAR` and `~` are expanded on the lab workstation, so only absolute paths reach the GPU host; usernames are the same on every machine. Each job's config is saved as `<output folder>/<job_id>/job.yaml` and runs with `--job-id`; the job ID defaults to the chosen folder or file name plus the date, editable. Nothing a GPU host reads is under a home folder. **Test connection** checks the default output folder really is shared: it writes a marker file there, checks the host sees it over SSH, and deletes it; if not, remote runs stay disabled with a message naming the folder. It never writes to input folders. | P4-02, P4-03, P4-05 |
| D44 | **Where model weights go (Dec 3, 2026).** Downloads run on the machine that will run the job (D42). otus already honours `HF_HUB_CACHE` (Hugging Face weights, including GPT-OSS), `CRISPERWHISPER_CACHE` (converted CrisperWhisper) and `OTUS_CACHE` (vLLM server environment, tokenizer vocabulary, warm-up marker); all default to the home folder. | Each machine entry (the local workstation and each GPU host) may set `cache_dir`, on that machine's own disk or on the shared file system (e.g. `/scratch/$USER/otus-cache`). The GUI runs check, download and run with `HF_HUB_CACHE`, `CRISPERWHISPER_CACHE` and `OTUS_CACHE` set under it (`huggingface/`, `crisperwhisper/`, `otus/`), the same three for all three commands so a check is valid for the run. Unset means otus' current defaults. CLI users over SSH set the same variables themselves (README). The Hugging Face token is never put on a command line. The GPU kernels vLLM, FlashInfer and Triton compile at warm-up may also be cached under the home folder; P4-05 starts by finding where they go on the GPU host and redirecting them under `cache_dir` too, so the warm-up marker never outlives its kernels. | P4-03, P4-05 |
| D45 | **Picking input files (Dec 3, 2026).** Full paths from a drag and drop are only available through script evaluation, which the page's content security policy blocks. | Native file and folder pickers only; no drag and drop. The page keeps a strict policy with no `'unsafe-eval'`. | P4-02, P4-03 |

### Open

None.

---

## P4-00: Review backend

**Goal:** every review action the GUI needs exists in the library, is tested without a GUI, and produces a clean transcript that reflects every decision.

**Depends on:** D29–D36.

**Scope**
- `otus.models`: the D32 changes to `AuditEvent`, `AuditAction` and `RedactionLayer` (schema version 2, version 1 still loads).
- `otus.store`: `review_path(file_id, mode)` and read/write of the review layer, atomic like every other artifact.
- New module `otus.review`. Pure functions on a `RedactionLayer` that return a new layer and append audit events, plus thin load/save helpers:
  - open a review: create it from the `detect_phi` layer on first open, report it stale if the source layer has changed (D29);
  - approve, reject, or undo (back to proposed) one span or several;
  - approve or reject every span with a given tag (D35);
  - add and remove a manual span (D33); retype a span (D34);
  - sign off and reopen (D31), with the review state kept in step automatically.
- `render_reviewed_clean` (D30) in `otus.stages.deid`, sharing `_render`.
- On sign-off, write to the export folder (`transcripts/<folder>/`): `<mode>.reviewed.clean.txt` and `<mode>.review.json`. The original transcript and the `detect_phi` outputs are never changed.

**Acceptance criteria**
- Each action changes only the targeted spans, appends one audit event per span changed with actor and timestamp, and moves the review state as D31 says.
- Changes to a signed-off layer raise until it is reopened; sign-off is refused while any span is proposed.
- A manual span overlapping a live span is refused; a manual span reuses the tag of an existing same-type, same-surface span.
- Rerunning `detect_phi` with a changed config leaves the review file untouched and opening it reports it stale.
- The reviewed clean text differs from the canonical text only inside approved, manual or threshold-redacted proposed spans; rejected spans appear as written.
- A version 1 `RedactionLayer` file loads.
- Sentinel test: running every review action and the export on a transcript containing the sentinel never puts the sentinel in logs or audit events.

## P4-01: Selected input files

**Goal:** a job can process one file, a few files, or a whole folder (D39).

**Depends on:** D39.

**Scope**
- `DataConfig.files` and `JobConfig.schema_version` 7 (older configs still load); `discover_inputs` honours it; `otus run --file` (repeatable) overrides it.
- `docs/design.md` → Configuration: one line on `data.files`.

**Acceptance criteria**
- With `files` set, only those files are discovered and hashed; a listed file that is missing, outside `input_dir` or has a disallowed extension fails at setup (exit code 2) with a message naming the path.
- Exports of a selected file land in the same folder as when its whole folder is processed.
- Without `files`, behaviour is unchanged.

## P4-02: GUI shell and jobs home screen

**Goal:** `otus gui` opens a native window that lists jobs and their files with pipeline status and review state (D26, D40).

**Depends on:** D26, D40, D43.

**Scope**
- First, a spike, reported before building on it (done; see D26): the toolkit installs alongside `torch` in the lockfile; the window opens with no HTTP server and no socket (checked under the network guard); the page loads only local files, with a content security policy that blocks remote content. New dependency, named in the summary.
- `otus gui` command; the GUI code lives outside the `otus` library package or in a `otus.gui` module that the library never imports.
- Settings file and settings page (D43).
- Jobs page: one row per job, expandable to its files, each with pipeline status (from `status.json`) and review state (from the review file, else "not started"). Refreshes while a job runs.
- Nothing loaded from the network. (Built with system fonts rather than bundled font files; bundling the mockup's fonts can come later.)

**Acceptance criteria**
- Window start-up opens no socket (test with the network guard and a stub window).
- The jobs listing is built by a library-side function from an output folder; tested on fixture output folders with finished, failed, running and reviewed files.
- No transcript text reaches logs from the GUI process (sentinel test).

## P4-03: New job, model check and running

**Goal:** a user picks files or a folder, sets options, checks or downloads models, runs the job and watches its progress (D28, D39, D41, D42).

**Depends on:** P4-01, P4-02, D41, D42, D43.

**Scope**
- New job page: pick files or a folder with the native pickers (no drag and drop, D45); job ID; transcript mode; where to run (this machine only until P4-05); entity type editor; Advanced YAML. The config is validated with the existing config loader before anything starts.
- Models: Check runs `otus models check`; if it fails, Download runs `otus models download`; Run stays disabled until Check passes.
- Run starts `otus run --config <job>/job.yaml --job-id <job_id>` in its own session, so closing the window does not stop it. Progress (per file, per stage) comes from the run log and `status.json`. Cancel sends Ctrl-C to the process group; the job can be resumed with Run. A finished job raises a desktop notification.
- "Rerun deidentification" on an existing job (stages from `detect_phi`).
- Verify the run log records the stage events the progress view needs at the level written to disk; if not, raise the level of those events (no transcript content).

**Acceptance criteria**
- With stub backends: a job started from the GUI layer runs to completion, its progress is reported per file and stage, and cancelling then rerunning resumes.
- An invalid edited config is refused with the validation message; nothing starts.
- Run is disabled while the model check fails.

**Notes (done, Dec 4, 2026)**
- The run log already records what the progress view needs: `stage_start` is a debug event, but the log file keeps every level, so no level was raised. The jobs page shows each file's running stage (a `stage_start` with no `stage_end` in the newest run log) and its status from `status.json`.
- The GUI runs `python -m otus` from its own environment (new `otus/__main__.py`), so the GUI and the runs are the same version. A run's PID goes to `<job>/run.pid` and its console output (log events and setup messages, no transcript text) to `<job>/console.log`; a setup error (exit code 2) is shown from its last lines.
- A model check is valid only until the job's config or this machine's `cache_dir` changes; Run is refused otherwise.
- "Edit" on a GUI job opens the same form with the inputs and ID fixed; "Rerun deidentification" runs `--start detect_phi`, so `detect_phi` reruns only if its config changed (otherwise it is skipped as complete).
- The output folder is set per job (default from Settings) and remembered (D43); the jobs list shows every remembered folder, and the page names a job by its folder, since IDs can repeat across output folders. The new-job form keeps what was entered when switching pages, until it is saved or discarded.
- Desktop notification: a Qt tray message when a run started by this window ends; runs started by an earlier window are not notified. "Runs on" shows this machine only until P4-05.

## P4-04: Review view

**Goal:** the mockup's review page, wired to `otus.review` (P4-00).

**Depends on:** P4-00, P4-02.

**Scope**
- Stats, highlighted spans with type and confidence, flagged edge cases, approve/reject, approve or reject all of a tag, add by selecting text, retype, keyboard navigation sorted by confidence or transcript order, raw and redacted views, sign-off and reopen, "stale review" prompt (D29). Offsets map between the transcript's canonical text and the displayed lines with `lines_of`.
- Every action is saved immediately (atomic write); reopening the app restores the review.
- After sign-off: open the export folder.

**Acceptance criteria**
- Taking a fixture transcript from unreviewed to signed off through the GUI layer produces a reviewed clean export that matches `render_reviewed_clean`.
- Sentinel test: no transcript text in logs from review actions.

**Notes (done, Dec 4, 2026)**
- Each file row in the jobs list has a Review button once PHI detection has run (not while the job runs). Any job in a known output folder with a manifest can be reviewed, including jobs run from the CLI; the run's own config (in its manifest) supplies the entity types and threshold.
- The view's answers are the only GUI answers that carry transcript text (lines with their canonical offsets, and spans); the page shows them as text nodes only. Errors from Pydantic or the file system are reported by type only.
- "Raw and redacted views" is a toggle: Raw shows the text with every span highlighted; Redacted replaces the spans the reviewed export would redact (D30) with their tags. Blind (the mockup's blind "Raw" mode, Dec 10, 2026; the default view) hides the detectors' proposals and shows only manual spans and approved ones; selecting words over a hidden proposal approves it (D33), so it appears there as a match. An approved span counts as a match whichever view it was approved in.
- Selecting text over a live span approves it with the chosen type (retyping it if needed) instead of adding a manual span (D33).
- A stale review stays usable; a banner offers "Start the review over", which archives it (D29).
- `otus.review.export_folder` is now public, for "Open export folder".

## P4-05: Running on a GPU workstation over SSH

**Goal:** a job, model check or download runs on the GPU host (D27, D28).

**Depends on:** P4-03.

**Depends on:** D43, D44.

**Scope**
- First, a spike on the GPU host, reported before building on it: with `cache_dir` set, run `otus models download` and one job, then list everything new under the home folder (vLLM, FlashInfer, Triton and torch compile caches). Each must move under `cache_dir` through an environment variable, or be reported.
- GPU host in settings, with a Test connection button (`ssh -o BatchMode=yes <host> <otus command> --version`, compared with the local version, plus the shared-folder marker check of D43).
- Check, download, run and cancel use the same commands as P4-03 prefixed with `ssh -o BatchMode=yes <host>`; runs start under `nohup` with a PID file in the job folder so they survive a closed window or dropped connection; Cancel signals that PID over SSH.
- Clear messages for: key not loaded, unknown host key ("connect once from a terminal"), `otus` missing or a different version on the host.

**Acceptance criteria**
- With a fake `ssh` on `PATH` that runs commands locally: run, progress, cancel and resume work as in P4-03.
- The command line sent over SSH contains only the `otus` command, flags, paths and the D44 cache variables.
- Nothing is written under the GPU host's home folder by check, download or run when `cache_dir` is set (from the spike's list).

## Later in this phase

- Hand edits to the text (D37).
- Storing reviewer corrections as labeled data (D37).
