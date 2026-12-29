"""Real selection/utility samples for T14 (fixtures de formatos reales).

Every fixture is verbatim from a real source -- a transcript, ``usage.jsonl``,
or the documented B6 record -- so the labeled-sample instrument is tested
against what actually happened, not against a shape the author imagined.

Sources named in each docstring so a reader can re-verify against the file.
"""

from __future__ import annotations

#: Verbatim from ``00_System/backlog.md`` B6 (the documented `docs` misfire).
#: The session transcript (``b94b08a1``) has rotated out of
#: ``~/.claude/projects/``; this sentence is the surviving primary evidence.
DOCS_MISFIRE_QUOTE = (
    "Skill(/docs) — a library-documentation lookup — fired on a request to "
    "*write* a didactic document."
)
DOCS_SESSION = "b94b08a1"

#: Verbatim user text preceding the only real ``doc-drift`` dispatch in the
#: corpus (session ``b257c11a``, 2026-08-10). The operator asked for a
#: documentation-update subagent; the harness matched it to ``doc-drift``.
DOC_DRIFT_USER_QUOTE = (
    "keep going with the workflow and also while u are at it have a subagent "
    "update the documentation and keeping it up to date and also cleaning any "
    "unnecesary stuff"
)

#: The ``Agent`` tool_use block that dispatched ``doc-drift`` in ``b257c11a``
#: (line 352 of the transcript). Trimmed to the fields the instrument reads.
DOC_DRIFT_AGENT_RECORD = {
    "type": "assistant",
    "message": {
        "role": "assistant",
        "content": [
            {
                "type": "tool_use",
                "id": "toolu_01P7jTzHwnrnHWtqodwWEL3X",
                "name": "Agent",
                "input": {
                    "description": "Update docs, find drift",
                    "subagent_type": "doc-drift",
                    "prompt": "You are auditing documentation drift in "
                    "/mnt/a/dev/frankenbrain (repo) and its vault at "
                    "/mnt/a/Obsidian/LLM_Workspace.",
                },
            }
        ],
    },
}

#: Canonical U4 ``skill_fire`` from the real ``usage.jsonl`` (line 25,
#: ``evt_3e47401c86fc4e238a11796d591417b9``, session ``70423524``).
SYSTEMATIC_DEBUGGING_FIRE = {
    "schema_version": "1.0",
    "event_id": "evt_3e47401c86fc4e238a11796d591417b9",
    "timestamp": "2026-08-29T02:39:14.850Z",
    "session_id": "70423524-9f8c-42a9-9bbf-43a498997bb1",
    "run_id": None,
    "actor": {"runtime": "claude-code", "agent": None, "model": None},
    "project": "frankenbrain",
    "event_type": "skill_fire",
    "payload": {"skill": "systematic-debugging", "cwd": "/home/example"},
    "result": {"status": "unknown"},
}

#: Legacy flat fire from the real ``usage.jsonl`` (line 5, session ``b257c11a``).
USING_VAULT_BRIDGES_FIRE = {
    "timestamp": "2026-08-10T14:19:16.046Z",
    "event": "fire",
    "skill": "using-vault-bridges",
    "session_id": "b257c11a-3428-4fce-b45a-3a718e7ce062",
    "cwd": "/mnt/a/dev/frankenbrain",
}

#: The labeled sample T14 ships with. Six records, all three labels, and the
#: mandatory positive control (``docs``/``b94b08a1``/``misfire``).
VALID_SAMPLE = {
    "schema_version": "1",
    "labels": ["used", "discarded", "misfire"],
    "controls": {
        "positive": {
            "skill": "docs",
            "session_id": "b94b08a1",
            "label": "misfire",
        }
    },
    "records": [
        {
            "session_id": "b94b08a1",
            "timestamp": "2026-08-04T00:00:00.000Z",
            "skill": "docs",
            "label": "misfire",
            "labeler": "operator",
            "evidence_quote": DOCS_MISFIRE_QUOTE,
            "evidence_source": "00_System/backlog.md B6",
            "provider": {"kind": "plugin", "name": "everything-claude-code"},
            "note": "Positive control (B6). Session rotated out of "
            "~/.claude/projects; label from documented human reading.",
        },
        {
            "session_id": "b257c11a-3428-4fce-b45a-3a718e7ce062",
            "timestamp": "2026-08-10T00:00:00.000Z",
            "skill": "doc-drift",
            "label": "used",
            "labeler": "operator",
            "evidence_quote": DOC_DRIFT_USER_QUOTE,
            "evidence_source": "transcript user record (b257c11a)",
            "provider": {"kind": "vault", "name": "doc-drift"},
            "note": "Only real doc-drift dispatch in corpus; subagent log "
            "under b257c11a/subagents confirms it executed.",
        },
        {
            "session_id": "b257c11a-3428-4fce-b45a-3a718e7ce062",
            "timestamp": "2026-08-10T14:19:16.046Z",
            "skill": "using-vault-bridges",
            "label": "used",
            "labeler": "operator",
            "evidence_quote": 'python -m src.read_note "00_System/session-pack.md"',
            "evidence_source": "transcript tool_use (b257c11a)",
            "provider": {"kind": "vault", "name": "using-vault-bridges"},
            "note": "Fire followed by real bridge invocations via Bash.",
        },
        {
            "session_id": "22f5a476-b82b-46d3-b54b-d18f960ad6cd",
            "timestamp": "2026-08-15T22:24:15.531Z",
            "skill": "superpowers:test-driven-development",
            "label": "used",
            "labeler": "operator",
            "evidence_quote": "Actuá como arquitecto e implementador de Frankenbrain.",
            "evidence_source": "transcript user record (22f5a476)",
            "provider": {"kind": "plugin", "name": "superpowers"},
            "note": "TDD handoff task; session followed the method.",
        },
        {
            "session_id": "3f2f4dc8-60fc-43c5-9c16-f1ce8a1e0d7e",
            "timestamp": "2026-08-12T17:35:24.442Z",
            "skill": "systematic-debugging",
            "label": "used",
            "labeler": "operator",
            "evidence_quote": "Estás trabajando en Frankenbrain, un bridge Python "
            "entre Ollama (modelos locales) y un vault Obsidian.",
            "evidence_source": "transcript user record (3f2f4dc8)",
            "provider": {"kind": "plugin", "name": "superpowers"},
            "note": "Debugging context; session followed the method.",
        },
        {
            "session_id": "0b481971-14a9-4f0c-8433-cbc6f9431992",
            "timestamp": "2026-08-05T16:45:27.774Z",
            "skill": "update-config",
            "label": "discarded",
            "labeler": "operator",
            "evidence_quote": "update-config",
            "evidence_source": "usage.jsonl (0b481971)",
            "provider": {"kind": "unknown", "name": None},
            "note": "No installed dir named update-config; session not in "
            "corpus. Label from usage.jsonl fire with no visible effect.",
        },
    ],
}

#: The same sample with the positive control removed -- must FAIL validation.
SAMPLE_WITHOUT_CONTROL = {
    "schema_version": "1",
    "labels": ["used", "discarded", "misfire"],
    "controls": {
        "positive": {
            "skill": "docs",
            "session_id": "b94b08a1",
            "label": "misfire",
        }
    },
    "records": [r for r in VALID_SAMPLE["records"] if r["skill"] != "docs"],
}

#: The same sample with the control mislabeled -- must FAIL validation.
SAMPLE_CONTROL_MISLABELED = {
    "schema_version": "1",
    "labels": ["used", "discarded", "misfire"],
    "controls": {
        "positive": {
            "skill": "docs",
            "session_id": "b94b08a1",
            "label": "misfire",
        }
    },
    "records": [
        {**r, "label": "used"} if r["skill"] == "docs" else r
        for r in VALID_SAMPLE["records"]
    ],
}
