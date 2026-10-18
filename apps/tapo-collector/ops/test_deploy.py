from pathlib import Path
import subprocess


OPS = Path(__file__).parent


def test_deploy_backup_runs_systemd_environment_from_clean_shell(tmp_path):
    fake_systemctl = tmp_path / "systemctl"
    log = tmp_path / "calls"
    fake_systemctl.write_text(
        "#!/bin/sh\n"
        f"echo \"$*\" >> '{log}'\n"
        "if [ \"$1\" = show ]; then echo success; fi\n",
        encoding="utf-8",
    )
    fake_systemctl.chmod(0o755)
    clean_env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    subprocess.run(["bash", str(OPS / "verified-backup.sh"), str(fake_systemctl)], env=clean_env, check=True)

    assert log.read_text(encoding="utf-8").splitlines() == [
        "reset-failed home-collector-backup.service",
        "start home-collector-backup.service",
        "show --property=Result --value home-collector-backup.service",
    ]
    unit = (OPS / "home-collector-backup.service").read_text(encoding="utf-8")
    assert "EnvironmentFile=/etc/home-collector/backup.env" in unit
