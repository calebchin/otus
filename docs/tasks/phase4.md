# Phase 4: Review GUI — Tasks

Phase goal (from `docs/design.md`): a reviewer can take a transcript from unreviewed to signed off, and the exported clean transcript reflects every decision.

The review logic is library code (`otus.review`) and is built and tested first, with no GUI (P4-00). The GUI is a thin layer over it and over `otus run` (P4-01 onwards). Do the tasks in order; finish one, run all checks, summarize, and stop.

---

## Decisions

The design doc was silent or had an open question on each item below. Tasks that depend on an open item must not start until the project owner records a decision here. Do not choose an answer yourself.

### Resolved

| ID | Question | Decision | Affects |
| --- | --- | --- | --- |
| D26 | **What form the GUI takes (Dec 3, 2026).** A browser-based local web app needs a TCP port, which hard rule 4 forbids even on loopback. | A native window on the lab workstation, built from the HTML mockup (`docs/mockups/ui.html`). JavaScript calls the Python library directly through the window toolkit's bridge; there is no HTTP server and no socket of any kind. Candidate toolkit: `pywebview[qt]` (pip-installable, no system packages), confirmed by a spike in P4-01. Users who work only over SSH use the CLI. "Native desktop app" leaves "Deferred to later versions". | P4-01, design doc |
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
| D40 | **A jobs home screen (Dec 3, 2026).** | The GUI opens on a list of jobs found under its output folder, each with its files, pipeline status and review state, read from the manifest, `status.json` and review files. No new state is stored for it. | P4-02 |
| D41 | **Job options in the GUI (Dec 3, 2026).** | The form shows transcript mode, where to run (this machine or the GPU host) and the stages (full run; "rerun deidentification" is an action on an existing job). Entity types can be edited per job: name, description, tag and action, with NER labels under Advanced. Everything else is the job's YAML under Advanced, validated before the job starts. Edits apply to that job's config only (saving them as reusable presets stays deferred). Changing entity types on an existing job reruns `detect_phi`, which marks any review stale (D29). | P4-03 |
| D42 | **Model check and download in the GUI (Dec 3, 2026).** Once issue #7 picks models per machine, the models a job needs are only known from its config and the machine it runs on. | Before a run, the GUI runs `otus models check --config <job>` on the machine that will run it (over SSH for the GPU host) and enables Run only when it passes. If models are missing, a Download button runs `otus models download --config <job>` there. Both are subprocesses, like runs (D28). Download needs a network connection; the GUI says so when it fails. | P4-03 |

### Open

| ID | Question | Proposed answer | Affects |
| --- | --- | --- | --- |
| D43 | **Where GUI jobs live and what they start from.** | A settings file, `~/.config/otus/gui.yaml`, holds the output folder, the GPU host (if any) and the base job config that new jobs start from (the lab's config with the data owners' entity types; if unset, a copy of `examples/job.yaml` shipped as package data). Each GUI job saves its config as `<output folder>/<job_id>/job.yaml` and runs with `--job-id`. The job ID defaults to the chosen folder or file name plus the date, editable. A settings page edits the settings file. | P4-02, P4-03 |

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
- First, a spike, reported before building on it: `pywebview[qt]` installs alongside `torch` in the lockfile; the window opens with no HTTP server and no socket (checked under the network guard); the page loads only local files, with a content security policy that blocks remote content; drag and drop yields full file paths. New dependency, named in the summary.
- `otus gui` command; the GUI code lives outside the `otus` library package or in a `otus.gui` module that the library never imports.
- Settings file and settings page (D43).
- Jobs page: one row per job, expandable to its files, each with pipeline status (from `status.json`) and review state (from the review file, else "not started"). Refreshes while a job runs.
- Fonts bundled with the app; nothing loaded from the network.

**Acceptance criteria**
- Window start-up opens no socket (test with the network guard and a stub window).
- The jobs listing is built by a library-side function from an output folder; tested on fixture output folders with finished, failed, running and reviewed files.
- No transcript text reaches logs from the GUI process (sentinel test).

## P4-03: New job, model check and running

**Goal:** a user picks files or a folder, sets options, checks or downloads models, runs the job and watches its progress (D28, D39, D41, D42).

**Depends on:** P4-01, P4-02, D41, D42, D43.

**Scope**
- New job page: pick files or a folder (dialogs and drag and drop); job ID; transcript mode; where to run (this machine only until P4-05); entity type editor; Advanced YAML. The config is validated with the existing config loader before anything starts.
- Models: Check runs `otus models check`; if it fails, Download runs `otus models download`; Run stays disabled until Check passes.
- Run starts `otus run --config <job>/job.yaml --job-id <job_id>` in its own session, so closing the window does not stop it. Progress (per file, per stage) comes from the run log and `status.json`. Cancel sends Ctrl-C to the process group; the job can be resumed with Run. A finished job raises a desktop notification.
- "Rerun deidentification" on an existing job (stages from `detect_phi`).
- Verify the run log records the stage events the progress view needs at the level written to disk; if not, raise the level of those events (no transcript content).

**Acceptance criteria**
- With stub backends: a job started from the GUI layer runs to completion, its progress is reported per file and stage, and cancelling then rerunning resumes.
- An invalid edited config is refused with the validation message; nothing starts.
- Run is disabled while the model check fails.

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

## P4-05: Running on a GPU workstation over SSH

**Goal:** a job, model check or download runs on the GPU host (D27, D28).

**Depends on:** P4-03.

**Scope**
- GPU host in settings, with a Test connection button (`ssh -o BatchMode=yes <host> otus --version`, compared with the local version).
- Check, download, run and cancel use the same commands as P4-03 prefixed with `ssh -o BatchMode=yes <host>`; runs start under `nohup` with a PID file in the job folder so they survive a closed window or dropped connection; Cancel signals that PID over SSH.
- Clear messages for: key not loaded, unknown host key ("connect once from a terminal"), `otus` missing or a different version on the host.

**Acceptance criteria**
- With a fake `ssh` on `PATH` that runs commands locally: run, progress, cancel and resume work as in P4-03.
- The command line sent over SSH contains only the `otus` command, flags and paths.

## Later in this phase

- Hand edits to the text (D37).
- Storing reviewer corrections as labeled data (D37).
