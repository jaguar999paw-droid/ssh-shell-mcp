"""Offline unit tests — no SSH host required.

Covers the security policy engine, the host registry (without connecting),
and the audit logger. Integration tests live in test_ssh_mcp.py.
"""
import pytest
import yaml

from server.connection_manager import ConnectionManager
from server.security import SecurityPolicy


@pytest.fixture
def policy_file(tmp_path):
    cfg = {
        "policies": {
            "host_allowlist": ["web*", "db01"],
            "command_blocklist": ["rm -rf /", "mkfs*", "shutdown*"],
            "command_allowlist": [],
            "rate_limit_rps": 2,
            "max_concurrent": 5,
            "connection_timeout": 10,
            "sandbox_users": {"web01": "readonly"},
        }
    }
    path = tmp_path / "policies.yaml"
    path.write_text(yaml.safe_dump(cfg))
    return str(path)


def test_policy_values_loaded(policy_file):
    pol = SecurityPolicy(policy_file)
    assert pol.host_allowlist == ["web*", "db01"]
    assert pol.command_blocklist == ["rm -rf /", "mkfs*", "shutdown*"]
    assert pol.rate_limit_rps == 2.0
    assert pol.max_concurrent == 5
    assert pol.connection_timeout == 10
    assert pol.sandbox_users == {"web01": "readonly"}


def test_host_allowlist_wildcards(policy_file):
    pol = SecurityPolicy(policy_file)
    assert pol.check_host("web01") is None
    assert pol.check_host("db01") is None
    assert "not in the allowlist" in pol.check_host("db02")
    assert "not in the allowlist" in pol.check_host("cache01")


def test_empty_allowlist_permits_all(tmp_path):
    path = tmp_path / "policies.yaml"
    path.write_text("policies: {}\n")
    pol = SecurityPolicy(str(path))
    assert pol.check_host("anything") is None


def test_command_blocklist_is_case_insensitive(policy_file):
    pol = SecurityPolicy(policy_file)
    assert pol.check_command("rm -rf /") is not None
    assert pol.check_command("RM -RF /") is not None
    assert pol.check_command("mkfs.ext4 /dev/sdb1") is not None
    assert pol.check_command("SHUTDOWN -h now") is not None
    assert pol.check_command("echo ok") is None


def test_command_allowlist_only_permits_matches(tmp_path):
    path = tmp_path / "policies.yaml"
    path.write_text(
        "policies:\n"
        "  command_allowlist:\n"
        "    - 'ls*'\n"
        "    - 'df*'\n"
    )
    pol = SecurityPolicy(str(path))
    assert pol.check_command("ls -la") is None
    assert pol.check_command("df -h") is None
    err = pol.check_command("cat /etc/passwd")
    assert err is not None
    assert "allowlist" in err


def test_rate_limit_is_per_host(policy_file):
    pol = SecurityPolicy(policy_file)
    assert pol.check_rate_limit("web01") is None
    assert pol.check_rate_limit("web01") is None
    assert pol.check_rate_limit("web01") is not None  # third call exceeds 2 req/s
    assert pol.check_rate_limit("web02") is None     # separate counter per host


def test_enforce_returns_first_relevant_error(policy_file):
    pol = SecurityPolicy(policy_file)
    assert "not in the allowlist" in pol.enforce("unknown-host", "ls")
    assert "blocked by policy" in pol.enforce("web01", "rm -rf /")
    assert pol.enforce("web01", "ls -la") is None


def test_repo_default_policy_blocks_dangerous_commands():
    pol = SecurityPolicy("config/policies.yaml")
    assert pol.check_command("rm -rf /") is not None
    assert pol.check_command("rm -rf /*") is not None
    assert pol.check_command(":(){:|:&};:") is not None
    assert pol.check_command("dd if=/dev/zero of=/dev/sda") is not None
    assert pol.check_command("ls -la") is None


def test_missing_policy_file_uses_permissive_defaults(tmp_path):
    pol = SecurityPolicy(str(tmp_path / "missing.yaml"))
    assert pol.host_allowlist == []
    assert pol.command_blocklist == []
    assert pol.rate_limit_rps == 10.0
    assert pol.check_host("any-host") is None
    assert pol.check_command("rm -rf /") is None


def test_connection_manager_registry_without_connecting(tmp_path):
    mgr = ConnectionManager(hosts_yaml=str(tmp_path / "absent.yaml"))
    mgr.register_host("web01", "10.0.0.5", user="deploy", port=2222, tags=["prod"])
    assert mgr.list_hosts() == [{
        "name": "web01",
        "host": "10.0.0.5",
        "port": 2222,
        "user": "deploy",
        "tags": ["prod"],
    }]
    assert "removed" in mgr.remove_host("web01")
    assert mgr.list_hosts() == []
    assert "not found" in mgr.remove_host("web01")


def test_audit_log_records_entries(tmp_path, monkeypatch):
    from server import audit

    monkeypatch.setattr(audit, "_audit_file", tmp_path / "audit.jsonl")
    monkeypatch.setattr(audit, "_history", [])
    audit.audit_log("web01", "echo hi", 0)

    history = audit.get_history(limit=10, host_filter="web01")
    assert len(history) == 1
    assert history[0]["command"] == "echo hi"
    assert history[0]["host"] == "web01"
    assert "echo hi" in (tmp_path / "audit.jsonl").read_text()
