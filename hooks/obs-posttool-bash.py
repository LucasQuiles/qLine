#!/usr/bin/env python3
"""PostToolUse(Bash) observability hook: records Bash commands with bounded previews.

Scope: Bash tool only. Exits 0 immediately for any other tool_name.

Privacy: Previews are bounded and pass through the secret registry first; if that check
cannot run, the preview is dropped. No full stdout/stderr capture.
Memory notes: file names of the project's memory notes that the command names or its output
lists (obs_utils.memory_notes); never text of a note.

Per-call steps (preamble handled by run_obs_hook):
  1. Exit early if tool_name != "Bash"
  2. Extract command, stdout, stderr from tool_input/tool_response
  3. Compute hashes, byte counts, bounded previews
  4. Emit bash.executed event via append_event()
  5. Append detail record to custom/bash_commands.jsonl
  6. Update bash_capture health subsystem
"""
import json
import os
from typing import Any

from hook_utils import run_fail_open, run_obs_hook, hash16, now_iso, scrub_secrets
from obs_utils import (
    append_event,
    update_health,
    record_error,
    _atomic_jsonl_append,
    memory_notes,
)

_HOOK_NAME = "obs-posttool-bash"
_EVENT_NAME = "PostToolUse"
_MAX_CMD_PREVIEW = 500
_MAX_STDOUT_PREVIEW = 500
_MAX_STDERR_PREVIEW = 200


def _handle(input_data: dict, session_id: str, package_root: str) -> None:
    tool_name = input_data.get("tool_name", "")
    if tool_name != "Bash":
        return

    tool_response = input_data.get("tool_response")
    if not isinstance(tool_response, dict):
        return

    # --- Extract fields ---
    tool_input: dict = input_data.get("tool_input", {})
    tool_ref = input_data.get("tool_use_id", "")
    command: str = tool_input.get("command", "")
    stdout: str = tool_response.get("stdout", "")
    stderr: str = tool_response.get("stderr", "")
    interrupted: bool = tool_response.get("interrupted", False)
    is_image: bool = tool_response.get("isImage", False)
    no_output_expected: bool = tool_response.get("noOutputExpected", False)

    # --- Compute bounded fields ---
    command_hash = hash16(command)
    stdout_hash = hash16(stdout)
    stderr_hash = hash16(stderr)
    stdout_bytes = len(stdout) if stdout else 0
    stderr_bytes = len(stderr) if stderr else 0
    command_preview = (scrub_secrets(command) or "")[:_MAX_CMD_PREVIEW]  # scrub first: a cut could hide a match
    stdout_preview = (scrub_secrets(stdout) or "")[:_MAX_STDOUT_PREVIEW]  # scrub first: a cut could hide a match
    stderr_preview = (scrub_secrets(stderr) or "")[:_MAX_STDERR_PREVIEW]  # scrub first: a cut could hide a match
    truncated = (
        len(command) > _MAX_CMD_PREVIEW
        or len(stdout) > _MAX_STDOUT_PREVIEW
        or len(stderr) > _MAX_STDERR_PREVIEW
    )

    # --- Emit event to ledger ---
    event_data: dict[str, Any] = {
        "tool": "Bash",
        "tool_ref": tool_ref,
        "command_hash": command_hash,
        "stdout_bytes": stdout_bytes,
        "stderr_bytes": stderr_bytes,
        "interrupted": interrupted,
    }

    append_event(
        package_root,
        "bash.executed",
        session_id,
        event_data,
        origin_type="posttool_hook",
        hook=_HOOK_NAME,
    )

    # --- Append detail record to side log ---
    detail_record: dict[str, Any] = {
        "ts": now_iso(),
        "session_id": session_id,
        "tool_ref": tool_ref,
        "command_hash": command_hash,
        "command_preview": command_preview,
        "stdout_bytes": stdout_bytes,
        "stderr_bytes": stderr_bytes,
        "stdout_preview": stdout_preview,
        "stderr_preview": stderr_preview,
        "stdout_hash": stdout_hash,
        "stderr_hash": stderr_hash,
        "interrupted": interrupted,
        "isImage": is_image,
        "noOutputExpected": no_output_expected,
        "truncated": truncated,
        **memory_notes(input_data, command, stdout),
    }

    custom_dir = os.path.join(package_root, "custom")
    bash_log_path = os.path.join(custom_dir, "bash_commands.jsonl")
    success = _atomic_jsonl_append(bash_log_path, detail_record)

    if success:
        update_health(package_root, "bash_capture", "healthy")
    else:
        record_error(
            package_root,
            "BASH_LOG_APPEND_FAILED",
            "warning",
            "bash_capture",
            "append_bash_commands_jsonl",
            message="Failed to append bash command record",
        )
        update_health(
            package_root, "bash_capture", "degraded",
            warning={"code": "BASH_LOG_APPEND_FAILED"},
        )


if __name__ == "__main__":
    run_fail_open(lambda: run_obs_hook(_handle, _HOOK_NAME, _EVENT_NAME), _HOOK_NAME, _EVENT_NAME)
