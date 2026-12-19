"""Local single-process server. Runtime data stays in the data directory."""
import os
from pathlib import Path
import sys
import secrets

root = Path(__file__).resolve().parent
data = root / "data"
data.mkdir(exist_ok=True)
os.chdir(data)
if __name__ == "__main__":
    os.environ["AZURE_MANAGER_REQUIRE_ENTRY"] = "true"
    entry_file = data / ".entry"
    if not entry_file.exists():
        with entry_file.open("x", encoding="ascii") as fp:
            fp.write(secrets.token_urlsafe(32))
    os.environ.setdefault("AZURE_MANAGER_ENTRY", entry_file.read_text(encoding="ascii").strip())
os.environ.setdefault("AZURE_MANAGER_DATABASE_URI", "sqlite:///" + (data / "database.db").as_posix())
os.environ.setdefault("AZURE_MANAGER_SECURE_COOKIE", "false")
sys.path.insert(0, str(root / "azure"))
from app import app
from waitress import serve

if __name__ == "__main__":
    from app import User
    with app.app_context():
        if not User.query.first():
            result = app.test_cli_runner().invoke(args=["bootstrap-admin"])
            if result.exception:
                raise result.exception
            print(result.output, flush=True)
    print("Azure 100 Console http://127.0.0.1:7777/" + os.environ["AZURE_MANAGER_ENTRY"], flush=True)
    if os.getenv("AZURE_MANAGER_OPEN_BROWSER") == "1":
        import webbrowser
        from waitress import create_server
        server = create_server(app, host="127.0.0.1", port=7777, threads=4)
        webbrowser.open("http://127.0.0.1:7777/" + os.environ["AZURE_MANAGER_ENTRY"])
        server.run()
    else:
        serve(app, host="127.0.0.1", port=7777, threads=4)
