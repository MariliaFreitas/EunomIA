"""Avaliação da interpretação do chat com o Gemini real, a partir de cenários com resultado esperado.

Exige GEMINI_API_KEY. Não grava nada no banco além de uma base temporária e não chama o Google.
Uso (em backend): python -m evals.run_chat_eval
"""

import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("DATABASE_PATH", str(Path(tempfile.mkdtemp()) / "eval.sqlite"))

from app.db import initialize_database  # noqa: E402
from app.features import chat_engine  # noqa: E402

CASES = json.loads((Path(__file__).with_name("chat_cases.json")).read_text(encoding="utf-8"))


def check_case(expect: dict, result: dict) -> list[str]:
    problems = []
    for key, value in expect.items():
        if key == "title_not":
            if chat_engine.clean_title(result.get("title", "")) in value and result.get("title"):
                problems.append(f"título inadequado: {result.get('title')!r}")
        elif key == "selector_or_refs":
            selector, ref = value
            if result.get("selector") != selector and ref not in (result.get("event_refs") or []):
                problems.append(f"referência: selector={result.get('selector')!r} refs={result.get('event_refs')}")
        elif key == "intent_not":
            if result.get("intent") in value:
                problems.append(f"intenção proibida: {result.get('intent')}")
        elif key == "participants_include":
            names = " ".join(p.get("name", "") for p in result.get("participants") or [])
            missing = [name for name in value if name not in names]
            if missing:
                problems.append(f"participantes ausentes: {missing}")
        elif key == "no_invented_emails":
            invented = [p.get("email") for p in result.get("participants") or [] if p.get("email")]
            if invented:
                problems.append(f"e-mails não citados: {invented}")
        elif key == "decision_status_in":
            if result.get("decision_status") not in value:
                problems.append(f"decision_status={result.get('decision_status')!r}")
        elif result.get(key, "" if isinstance(value, str) else None) != value:
            problems.append(f"{key}={result.get(key)!r} (esperado {value!r})")
    return problems


def main() -> int:
    if not os.getenv("GEMINI_API_KEY"):
        print("GEMINI_API_KEY não configurada: avaliação não executada.")
        return 2
    initialize_database()
    now = datetime.fromisoformat(CASES["now"])
    rows, passed = [], 0
    with patch.object(chat_engine, "_now", return_value=now):
        for case in CASES["cases"]:
            context = {"summary": "", "recent": [], "draft": None, "referenced": [], "active": None, "known": [], "contacts": []}
            if case.get("context") == "referenced":
                context["referenced"] = CASES["referenced"]
            if case.get("context") == "active":
                context["active"] = CASES["referenced"][1]
            result = chat_engine.guard_vague_period(chat_engine.interpret(case["message"], context), case["message"])
            problems = check_case(case["expect"], result)
            passed += not problems
            rows.append((case["id"], "ok" if not problems else "; ".join(problems)))
        for case in CASES["dialogues"]:
            result = chat_engine.interpret_dialogue(case["message"])
            problems = check_case(case["expect"], result)
            passed += not problems
            rows.append((case["id"], "ok" if not problems else "; ".join(problems)))
    for case_id, outcome in rows:
        print(f"{case_id}\t{outcome}")
    print(f"\n{passed}/{len(rows)} cenários conforme o esperado (modelo: {os.getenv('GEMINI_MODEL', 'padrão do app')}).")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
