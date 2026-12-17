"""Run once in a signed-in Yandex Cloud Shell. Never print the API key."""
import datetime
import hashlib
import platform
import tarfile
import tempfile
from pathlib import Path
from urllib.request import urlretrieve
import json
import os
import shutil
import subprocess
import sys

REPO = "cezarpmp-cmd/redico-services"
SECRET = "YANDEX_SPEECHKIT_API_KEY"
ACCOUNT = "redico-hubs-tts"
ROLE = "ai.speechkit-tts.user"
SCOPE = "yc.ai.speechkitTts.execute"


def run(*args, stdin=None):
    result = subprocess.run(args, input=stdin, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE)
    if result.returncode:
        # Never echo credential-bearing response bodies or CLI debug output.
        raise RuntimeError("Ошибка выполнения " + " ".join(args[:3]))
    return result.stdout.strip()


def yc(*args):
    return json.loads(run("yc", *args, "--format", "json"))


def ensure_gh(tmp):
    if shutil.which("gh"):
        return
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("Установите GitHub CLI с https://cli.github.com/")
    name = "gh_2.74.2_linux_amd64"
    archive = Path(tmp) / "gh.tar.gz"
    print("Загрузка GitHub CLI из официального релиза во временный каталог.")
    urlretrieve(f"https://github.com/cli/cli/releases/download/v2.74.2/{name}.tar.gz", archive)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != (
        "c421091ae5800390e6aef1f50bfda59cc1d4f2ef2200bcd4e1a662c05c28c444"
    ):
        raise RuntimeError("Ошибка проверки контрольной суммы GitHub CLI")
    binary = Path(tmp) / "gh"
    with tarfile.open(archive) as tar:
        binary.write_bytes(tar.extractfile(name + "/bin/gh").read())
    binary.chmod(0o700)
    os.environ["PATH"] = tmp + os.pathsep + os.environ["PATH"]


def setup(tmp):
    if not shutil.which("yc"):
        raise RuntimeError("Запустите из Яндекс Cloud Shell с активным профилем yc.")
    ensure_gh(tmp)
    os.environ.pop("GH_DEBUG", None)
    os.environ["GH_HOST"] = "github.com"
    if subprocess.run(["gh", "auth", "status", "--hostname", "github.com"],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        os.environ["GH_CONFIG_DIR"] = str(Path(tmp) / "config")
        subprocess.run(["gh", "auth", "login", "--hostname", "github.com",
                        "--web", "--git-protocol", "https"], check=True)
    names = run("gh", "secret", "list", "--repo", REPO, "--json", "name",
                "--jq", ".[].name").splitlines()
    if SECRET not in names:
        folder_id = run("yc", "config", "get", "folder-id")
        folder = yc("resource-manager", "folder", "get", "--id", folder_id)
        print(f"Каталог Яндекс Cloud: {folder['name']} ({folder_id})")
        print(f"Сервисный аккаунт {ACCOUNT}, роль {ROLE}, ключ только для синтеза на 24 часа.")
        print(f"Секрет будет сохранён в {REPO}. Синтез 180 реплик может тарифицироваться.")
        if input("Введите ДА для запуска: ").strip().upper() != "ДА":
            return
        accounts = yc("iam", "service-account", "list", "--folder-id", folder_id)
        account = next((a for a in accounts if a["name"] == ACCOUNT), None)
        if account is None:
            account = yc("iam", "service-account", "create", "--folder-id", folder_id,
                         "--name", ACCOUNT, "--description", "REDICO hub voiceovers")
        sa = account["id"]
        run("yc", "resource-manager", "folder", "add-access-binding", "--id", folder_id,
            "--role", ROLE, "--service-account-id", sa)
        end = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=24)
        key = yc("iam", "api-key", "create", "--service-account-id", sa, "--scopes", SCOPE,
                 "--expires-at", end.strftime("%Y-%m-%dT%H:%M:%SZ"))
        try:
            run("gh", "secret", "set", SECRET, "--repo", REPO, stdin=key["secret"])
        except BaseException:
            run("yc", "iam", "api-key", "delete", "--id", key["api_key"]["id"])
            raise
        finally:
            del key
        print("Ключ сохранён в GitHub Actions. Срок действия — 24 часа.")
    else:
        print("Секрет уже есть. Использую его без замены.")
    run("gh", "workflow", "run", "hub-voice.yml", "--repo", REPO, "--ref", "main")
    print(f"Озвучка запущена: https://github.com/{REPO}/actions/workflows/hub-voice.yml")


if __name__ == "__main__":
    try:
        with tempfile.TemporaryDirectory() as tmp:
            setup(tmp)
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
