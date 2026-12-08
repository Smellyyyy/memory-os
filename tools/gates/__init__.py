"""Gate dispatcher package: rules-as-data gate for Claude Code hooks.

Usage (library; the CLI entry point is tools/hook_gate_dispatcher.py):

    python3 tools/hook_gate_dispatcher.py < event.json      # one hook event on stdin
    python3 -m tools.gates.replay --log ... --rules ...     # replay runner (phase 2)

Modules: rules (YAML load/validate), match (event/target matching), checks (the five check
types), state (per-session counters), judge (lane question), log (one JSON row per fire),
dispatch (run one event). See plans/gate-dispatcher-2026-10/SPEC.md.
"""

__all__ = ["rules", "match", "checks", "state", "judge", "log", "dispatch"]
