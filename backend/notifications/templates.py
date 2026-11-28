"""Fixed email templates (spec 17.2, 17.4): templates/<name>/<lang>.json with
`subject`, `body_text`, `body_html`, using {placeholders}. Unknown languages
fall back to `en`. Values are HTML-escaped for body_html (and never contain
raw customer HTML), so customer text can't inject markup or links."""

import html
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
FALLBACK_LANGUAGE = "en"
RTL_LANGUAGES = frozenset({"ar", "ur"})


class TemplateNotFound(LookupError):
    pass


@dataclass(frozen=True)
class RenderedEmail:
    subject: str
    body_text: str
    body_html: str
    language: str


@lru_cache(maxsize=128)
def _load(name: str, language: str) -> dict[str, str]:
    path = TEMPLATES_DIR / name / f"{language}.json"
    if not path.is_file():
        raise TemplateNotFound(f"{name}/{language}")
    data = json.loads(path.read_text(encoding="utf-8"))
    return {key: str(data[key]) for key in ("subject", "body_text", "body_html")}


def available_languages(name: str) -> list[str]:
    return sorted(p.stem for p in (TEMPLATES_DIR / name).glob("*.json"))


def render(name: str, language: str, values: dict[str, str]) -> RenderedEmail:
    try:
        template, used = _load(name, language), language
    except TemplateNotFound:
        template, used = _load(name, FALLBACK_LANGUAGE), FALLBACK_LANGUAGE
    plain = {key: value.replace("\r", "") for key, value in values.items()}
    escaped = {key: html.escape(value).replace("\n", "<br>") for key, value in plain.items()}
    direction = "rtl" if used.split("-")[0] in RTL_LANGUAGES and used != "ur-Latn" else "ltr"
    return RenderedEmail(
        subject=template["subject"].format(**{k: v.replace("\n", " ") for k, v in plain.items()}),
        body_text=template["body_text"].format(**plain),
        body_html=template["body_html"].format(dir=direction, lang=html.escape(used), **escaped),
        language=used,
    )
