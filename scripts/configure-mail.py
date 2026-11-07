"""Set GitHub secrets without exposing passwords in files or process arguments."""
from __future__ import annotations

import getpass
import subprocess
import sys

REPOSITORY = "roy888682/daily-market-research"


def gh(*arguments, secret_input=None):
    result = subprocess.run(["gh", *arguments], input=secret_input, text=True,
                            capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError("GitHub 설정 실패: 로그인과 저장소 접근 권한을 확인하세요.")
    return result.stdout


def main():
    try:
        gh("api", "user", "--jq", ".login")
        username = input("발신 Gmail [hansharedid@gmail.com]: ").strip() or "hansharedid@gmail.com"
        password = getpass.getpass("Google 앱 비밀번호 (화면에 표시되지 않음): ").replace(" ", "")
        if not password or "@" not in username or any(c in username for c in "\r\n"):
            print("입력을 확인하세요. 설정을 저장하지 않았습니다.")
            return 1
        for name, value in (("SMTP_USERNAME", username), ("SMTP_PASSWORD", password),
                            ("REPORT_TO", "ykhan@dacpole.com")):
            gh("secret", "set", name, "--repo", REPOSITORY, secret_input=value)
        password = ""
        print("암호화된 GitHub Secrets에 저장했습니다. 예약은 아직 켜지지 않았습니다.")
        print("Actions에서 send_email 시험 실행 후 수신을 확인하고 REPORT_ENABLED=true로 설정하세요.")
        return 0
    except (RuntimeError, OSError):
        print("설정 실패: GitHub CLI 로그인과 저장소 접근을 확인하세요.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
