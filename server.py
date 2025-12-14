# server.py
import os
import re
import json
import shutil
from pathlib import Path
from flask import Flask, request, jsonify, send_from_directory, abort
from flask_cors import CORS
from git import Repo, GitCommandError, RemoteProgress

# --- CONFIG ---
BASE_DIR = Path(__file__).resolve().parent
REPOS_ROOT = BASE_DIR / "repos"  # where clones are stored
REPOS_ROOT.mkdir(exist_ok=True)

app = Flask(__name__, static_folder="static", static_url_path="/static")
CORS(app)  # safe while on localhost; for production use more restrictive config.

# Simple in-memory map of last-used repo path keyed by sanitized repo name
last_repo_map = {}

# --- helpers ---
def sanitize_repo_name(repo_url: str) -> str:
    # produce a simple folder name from URL: replace non-alphanum with underscore
    name = re.sub(r"[^0-9A-Za-z\-_.]", "_", repo_url)
    return name[:200]

def repo_path_for(repo_url: str) -> Path:
    name = sanitize_repo_name(repo_url)
    return REPOS_ROOT / name

def tokenized_url(repo_url: str, token: str) -> str:
    if not token:
        return repo_url
    # repo_url expected like https://github.com/user/repo.git
    if repo_url.startswith("https://"):
        return repo_url.replace("https://", f"https://{token}@")
    return repo_url

def list_repo_files(path: Path):
    # return top-level file list for UI
    files = []
    for root, dirs, filenames in os.walk(path):
        # skip .git folder
        if ".git" in root.split(os.sep):
            continue
        for f in filenames:
            # create path relative to repo root
            rel = os.path.relpath(os.path.join(root, f), path)
            files.append(rel.replace("\\", "/"))
    return sorted(files)

# --- API endpoints ---

@app.route("/")
def index():
    # serve static index (we will create static/index.html below)
    return send_from_directory(BASE_DIR, "index.html")

@app.route("/api/git/clone", methods=["POST"])
def api_clone():
    data = request.get_json(force=True)
    repo_url = data.get("repo_url")
    token = data.get("token") or ""
    branch = data.get("branch") or None

    if not repo_url:
        return jsonify({"success": False, "error": "Missing repo_url"}), 400

    path = repo_path_for(repo_url)
    # If exists, try to fetch and checkout branch
    try:
        if path.exists() and (path / ".git").exists():
            repo = Repo(path)
            remote = repo.remotes.origin
            # use token if provided - set temporarily
            if token:
                remote.set_url(tokenized_url(repo_url, token))
            remote.fetch()
            if branch:
                repo.git.checkout(branch)
            file_tree = list_repo_files(path)
            last_repo_map[sanitize_repo_name(repo_url)] = str(path)
            return jsonify({"success": True, "message": "Repository updated", "file_tree": file_tree})
        else:
            # clone
            clone_url = tokenized_url(repo_url, token)
            repo = Repo.clone_from(clone_url, str(path))
            if branch:
                try:
                    repo.git.checkout(branch)
                except Exception:
                    pass
            file_tree = list_repo_files(path)
            last_repo_map[sanitize_repo_name(repo_url)] = str(path)
            return jsonify({"success": True, "message": "Repository cloned", "file_tree": file_tree})
    except GitCommandError as e:
        return jsonify({"success": False, "error": f"Git error: {str(e)}"}), 500
    except Exception as e:
        return jsonify({"success": False, "error": f"Error: {str(e)}"}), 500

@app.route("/api/git/fetch", methods=["POST"])
def api_fetch():
    data = request.get_json(force=True)
    repo_url = data.get("repo_url")
    token = data.get("token") or ""
    if not repo_url:
        return jsonify({"success": False, "error": "Missing repo_url"}), 400

    path = repo_path_for(repo_url)
    if not (path.exists() and (path / ".git").exists()):
        return jsonify({"success": False, "error": "Repository not cloned yet"}), 400

    try:
        repo = Repo(path)
        remote = repo.remotes.origin
        if token:
            remote.set_url(tokenized_url(repo_url, token))
        remote.fetch()
        file_tree = list_repo_files(path)
        return jsonify({"success": True, "message": "Fetch completed", "file_tree": file_tree})
    except GitCommandError as e:
        return jsonify({"success": False, "error": f"Git error: {str(e)}"}), 500
    except Exception as e:
        return jsonify({"success": False, "error": f"Error: {str(e)}"}), 500

@app.route("/api/git/push", methods=["POST"])
def api_push():
    """
    Expects JSON:
    {
      "repo_url": "...",
      "token": "...",           # optional
      "branch": "main",        # branch name
      "commit_message": "msg",
      "files": { "path/in/repo.py": "file content", ... }
    }
    """
    data = request.get_json(force=True)
    repo_url = data.get("repo_url")
    token = data.get("token") or ""
    branch = data.get("branch") or "main"
    commit_message = data.get("commit_message", "").strip()
    files = data.get("files", {})

    if not repo_url:
        return jsonify({"success": False, "error": "Missing repo_url"}), 400
    if not commit_message:
        return jsonify({"success": False, "error": "Missing commit_message"}), 400

    path = repo_path_for(repo_url)
    if not (path.exists() and (path / ".git").exists()):
        return jsonify({"success": False, "error": "Repository not cloned yet"}), 400

    try:
        repo = Repo(path)
        # write files into repo working tree
        for rel_path, content in files.items():
            target = path / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "w", encoding="utf-8") as f:
                f.write(content)

        # stage files
        repo.git.add(all=True)
        # commit
        repo.index.commit(commit_message)
        # push using token if provided
        remote = repo.remotes.origin
        if token:
            remote.set_url(tokenized_url(repo_url, token))
        push_info = remote.push(refspec=f"HEAD:{branch}")
        # inspect push result
        ok = True
        msgs = []
        for info in push_info:
            if info.flags & info.ERROR:
                ok = False
                msgs.append(str(info.summary))
            else:
                msgs.append(str(info.summary))
        if ok:
            file_tree = list_repo_files(path)
            return jsonify({"success": True, "message": "Pushed successfully", "push_result": msgs, "file_tree": file_tree})
        else:
            return jsonify({"success": False, "error": "Push failed", "details": msgs}), 500

    except GitCommandError as e:
        return jsonify({"success": False, "error": f"Git error: {str(e)}"}), 500
    except Exception as e:
        return jsonify({"success": False, "error": f"Error: {str(e)}"}), 500

@app.route("/api/git/files", methods=["POST"])
def api_list_files():
    data = request.get_json(force=True)
    repo_url = data.get("repo_url")
    if not repo_url:
        return jsonify({"success": False, "error": "Missing repo_url"}), 400
    path = repo_path_for(repo_url)
    if not (path.exists() and (path / ".git").exists()):
        return jsonify({"success": False, "error": "Repository not cloned yet"}), 400
    try:
        files = list_repo_files(path)
        return jsonify({"success": True, "file_tree": files})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

# static file serving helper for convenience (if frontend references /static/...)
@app.route("/static/<path:filename>")
def static_files(filename):
    static_dir = BASE_DIR / "static"
    return send_from_directory(static_dir, filename)

if __name__ == "__main__":
    app.run(debug=True, port=5000)
