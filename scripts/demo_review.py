"""Open the otus GUI on demo jobs made with stub backends: no models, no audio, fake PHI.

    uv run python scripts/demo_review.py [folder]      # default: ./otus-demo

Each run adds two jobs (demo-<n>-CECA_014, demo-<n>-LEDS_203), one fake interview each.
The GUI uses its own settings in <folder>/cfg, so your real settings are untouched.
"""

import os
import sys
from pathlib import Path

import yaml

from otus.backends import registry
from otus.backends.registry import BackendKind
from otus.backends.stubs import StubAudioLoader, StubDiarizer, StubNERDetector, StubTranscriber
from otus.config import PROVISIONAL_ENTITY_TYPES, load_config
from otus.runner import run_job

INTERVIEWS = {
    "CECA_014.wav": (
        "Thanks for coming in today can you tell me where you grew up "
        "Mostly in Harrow Creek a small town up north we moved there when I was six "
        "Who lived with you at home back then "
        "My mum my stepdad Derek Lyle and my little brother Tomas my nan Ruth Abernathy "
        "lived two streets over on Willow Lane "
        "How would you describe your relationship with your stepdad "
        "Cold mostly he worked nights at Calder Freight and we kept out of his way "
        "Was there anyone you felt close to "
        "My teacher Mrs Penhallow she drove me home on my birthday 14 March because no one came "
        "And later as a teenager "
        "I stayed with Ruth until I got a job at the Harrow Creek library "
        "you can still reach me there on 07700 900461"
    ),
    "LEDS_203.wav": (
        "Can you describe a typical week for you "
        "I work as a nurse at Saint Albans Hospital in Easton most days "
        "my partner Priya Shah looks after our son Jonah "
        "Do you have support from family "
        "My sister Clara lives in Brookfield we speak every Sunday "
        "my date of birth is 2 June 1985 if you need it"
    ),
}
NER = {  # fake surface -> NER label (mapped to entity types by the provisional config)
    "Harrow Creek": "city",
    "Derek Lyle": "first_name",
    "Tomas": "first_name",
    "Ruth Abernathy": "first_name",
    "Ruth": "first_name",
    "Willow Lane": "street_address",
    "Calder Freight": "company_name",
    "Penhallow": "last_name",
    "14 March": "date",
    "07700 900461": "phone_number",
    "six": "age",
    "nurse": "occupation",
    "Saint Albans Hospital": "company_name",
    "Easton": "city",
    "Priya Shah": "first_name",
    "Jonah": "first_name",
    "Clara": "first_name",
    "Brookfield": "city",
    "2 June 1985": "date_of_birth",
}

root = Path(sys.argv[1] if len(sys.argv) > 1 else "otus-demo").resolve()
inputs, out = root / "in", root / "out"
inputs.mkdir(parents=True, exist_ok=True)
for name in INTERVIEWS:
    (inputs / name).write_bytes(name.encode())  # never decoded: the stub loader ignores it

registry.register(BackendKind.AUDIO_LOADER, "default", lambda _: StubAudioLoader(duration_s=60))
registry.register(BackendKind.DIARIZER, "stub", lambda _: StubDiarizer(turn_s=6))
registry.register(BackendKind.NER, "stub", lambda _: StubNERDetector(NER))
# One fixed text per file: the stub transcriber is built per job, so run one job per file.
n = 1 + len(list(out.glob("demo-*-CECA_014")))
job_id = f"demo-{n}"
for name, text in INTERVIEWS.items():
    registry.register(BackendKind.TRANSCRIBER, "stub", lambda _, t=text: StubTranscriber(text=t))
    raw = {
        "data": {"input_dir": str(inputs), "files": [name], "output_dir": str(out)},
        "diarization": {"model": "stub", "llm_correction": False},
        "transcription": {"model": "stub"},
        "deid": {
            "ner_model": "stub",
            "llm_model": "stub",
            "entity_types": [e.model_dump(mode="json") for e in PROVISIONAL_ENTITY_TYPES],
        },
    }
    config_path = root / f"{job_id}-{name}.yaml"
    config_path.write_text(yaml.safe_dump(raw))
    run_job(load_config(config_path), f"{job_id}-{Path(name).stem}")

cfg = root / "cfg" / "otus"
cfg.mkdir(parents=True, exist_ok=True)
(cfg / "site.yaml").write_text(yaml.safe_dump({"output_dir": str(out)}))
os.environ["XDG_CONFIG_HOME"] = str(root / "cfg")
os.environ.pop("OTUS_SITE_CONFIG", None)

from otus.gui.app import main  # noqa: E402

sys.exit(main())
