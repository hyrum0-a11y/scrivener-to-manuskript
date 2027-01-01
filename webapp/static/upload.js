// Sends a picked folder (or .zip) in small pieces that survive a shaky
// connection: a piece that drops is sent again, and if the connection stays
// down, pressing the button again carries on from where it stopped. Each
// file goes with its path inside the folder; hidden folders like .obsidian
// and .git are skipped, and, if the form has data-only="<regex>", every file
// whose path doesn't match it. The form is then posted with the upload's id
// instead of the files (see webapp/uploads.py). Without JavaScript the form
// still posts normally.
(function () {
  const form = document.getElementById("upload");
  const folder = document.getElementById("folder");
  const zip = document.getElementById("vault");
  const summary = document.getElementById("folder-summary");
  const errorBox = document.getElementById("error");
  const button = document.getElementById("submit");
  const label = button.textContent;
  const maxBytes = Number(form.dataset.maxMb) * 1024 * 1024;

  const PIECE = 256 * 1024;        // bytes per request
  const PARALLEL = 3;              // requests at once
  const WAITS = [1, 2, 4, 8, 15, 15, 15, 15];  // seconds between tries (about a minute and a quarter)
  const TIMEOUT = 60 * 1000;       // give up on one request after this long

  const only = form.dataset.only ? new RegExp(form.dataset.only, "i") : null;
  const wanted = (f) => !f.webkitRelativePath.split("/").some((part) => part.startsWith(".")) &&
    (!only || only.test(f.webkitRelativePath));
  const picked = () => Array.from(folder.files).filter(wanted);

  class Stop extends Error {}       // show the message and stop
  class Gone extends Error {}       // the server forgot the upload: start a new one
  class Offline extends Error {}    // still no connection after every retry

  let session = null;  // {id, key, have: Map(path -> bytes the server has)}

  function showError(text) {
    errorBox.textContent = text;
    errorBox.hidden = false;
    errorBox.scrollIntoView({ block: "nearest" });
  }

  function busy(text) {
    button.disabled = true;
    button.textContent = text;
  }

  const sleep = (s) => new Promise((r) => setTimeout(r, s * 1000));

  async function request(url, options) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), TIMEOUT);
    try {
      return await fetch(url, { ...options, signal: ctl.signal });
    } finally {
      clearTimeout(timer);
    }
  }

  // One request, tried again while the connection (or the server) is down.
  // handle(resp) returns a result, or undefined to try again.
  async function withRetries(send, handle, onRetry) {
    for (let attempt = 0; ; attempt++) {
      let resp = null;
      try {
        resp = await send();
      } catch (e) {
        if (e instanceof Stop) throw e;
      }
      if (resp && resp.status < 500 && resp.status !== 408 && resp.status !== 429) {
        const result = await handle(resp);
        if (result !== undefined) return result;
      }
      if (attempt >= WAITS.length) throw new Offline();
      onRetry();
      await sleep(WAITS[attempt]);
    }
  }

  async function errorText(resp) {
    try {
      const data = await resp.clone().json();
      if (data.error) return data.error;
    } catch (e) { /* not JSON */ }
    const page = new DOMParser().parseFromString(await resp.text(), "text/html");
    const msg = page.getElementById("error");
    return msg && msg.textContent.trim() ? msg.textContent.trim() : `Upload failed (${resp.status}).`;
  }

  async function readPiece(file, path, start) {
    try {
      return await file.slice(start, start + PIECE).arrayBuffer();
    } catch (e) {
      throw new Stop(`This device couldn't read "${path}". If the folder is still syncing or downloading, ` +
                     "wait until it has finished, pick the folder again and try again.");
    }
  }

  async function startUpload() {
    return withRetries(() => request("/uploads", { method: "POST" }), async (resp) => {
      if (!resp.ok) throw new Stop(await errorText(resp));
      return (await resp.json()).id;
    }, () => busy("Reconnecting…"));
  }

  async function sendFile(item, progress) {
    const { file, path } = item;
    let have = session.have.get(path);
    if (have !== undefined && have >= file.size) return;
    have = have || 0;
    do {
      const piece = await readPiece(file, path, have);
      const offset = have;
      have = await withRetries(
        () => request(`/uploads/${session.id}`, {
          method: "POST", body: piece,
          headers: { "Content-Type": "application/octet-stream", "X-Offset": String(offset),
                     "X-File-Path": encodeURIComponent(path) },
        }),
        async (resp) => {
          if (resp.status === 404) throw new Gone();
          if (resp.ok || resp.status === 409) {
            const data = await resp.json();
            if (typeof data.have === "number") return data.have;
          }
          throw new Stop(await errorText(resp));
        },
        () => busy("Connection dropped. Retrying…"));
      session.have.set(path, have);
      progress();
    } while (have < file.size);
  }

  async function sendAll(items, key) {
    if (!session || session.key !== key) session = { id: await startUpload(), key, have: new Map() };
    const total = items.reduce((n, it) => n + it.file.size, 0) || 1;
    const progress = () => {
      let sent = 0;
      for (const it of items) sent += Math.min(session.have.get(it.path) || 0, it.file.size);
      busy(`Uploading… ${Math.floor((100 * sent) / total)}%`);
    };
    progress();
    const queue = items.slice();
    let failed = null;  // once one file fails, the others stop after their current piece
    const worker = async () => {
      while (queue.length && !failed) {
        try {
          await sendFile(queue.shift(), progress);
        } catch (e) {
          failed = failed || e;
        }
      }
    };
    await Promise.all(Array.from({ length: PARALLEL }, worker));
    if (failed) throw failed;
  }

  async function finish(kind) {
    const data = new FormData();
    for (const [k, value] of new FormData(form)) {
      if (typeof value === "string") data.append(k, value);  // checkboxes and text boxes, not files
    }
    data.append("upload_id", session.id);
    data.append("upload_kind", kind);
    busy("Starting…");
    return withRetries(() => request(form.action, { method: "POST", body: data }), async (resp) => {
      if (resp.redirected) return resp.url;
      session = null;  // the server has either used the upload or dropped it
      throw new Stop(await errorText(resp));
    }, () => busy("Reconnecting…"));
  }

  folder.addEventListener("change", () => {
    // Some phone browsers can't pick a folder and hand over loose files instead,
    // without the folder paths the converter needs. Point to the .zip box.
    if (folder.files.length && !folder.files[0].webkitRelativePath) {
      folder.value = "";
      summary.textContent = "This browser can't send a whole folder. Zip it in your files app, then pick the .zip below.";
      zip.closest("details").open = true;
      return;
    }
    const files = picked();
    const mb = files.reduce((n, f) => n + f.size, 0) / 1024 / 1024;
    const name = files.length ? files[0].webkitRelativePath.split("/")[0] : "";
    summary.textContent = files.length
      ? `${name}: ${files.length} files, ${mb.toFixed(1)} MB`
      : "No book files found in that folder.";
    zip.value = "";
  });

  zip.addEventListener("change", () => {
    folder.value = "";
    summary.textContent = "";
  });

  form.addEventListener("submit", async (event) => {
    const files = picked();
    const zipFile = zip.files.length ? zip.files[0] : null;
    if (!files.length && !zipFile) return;  // let the server say what's missing
    event.preventDefault();
    errorBox.hidden = true;
    const boxes = form.querySelectorAll('input[name="formats"]');
    if (boxes.length && !form.querySelector('input[name="formats"]:checked')) {
      showError("Tick at least one format to make.");
      return;
    }
    const items = files.length
      ? files.map((f) => ({ file: f, path: f.webkitRelativePath }))
      : [{ file: zipFile, path: zipFile.name.replace(/[\\/]/g, "_") }];
    const total = items.reduce((n, it) => n + it.file.size, 0);
    if (total > maxBytes) {
      showError(`That ${files.length ? "folder" : "file"} is ${(total / 1024 / 1024).toFixed(0)} MB, over the ` +
                `${form.dataset.maxMb} MB limit. Move large files you don't need for the book out of the vault and try again.`);
      return;
    }
    const key = items.map((it) => `${it.path}\n${it.file.size}\n${it.file.lastModified}`).join("\n");
    try {
      for (let fresh = 0; ; fresh++) {
        try {
          await sendAll(items, key);
          break;
        } catch (e) {
          if (!(e instanceof Gone) || fresh) throw e;
          session = null;  // expired (or the site restarted): start over once
        }
      }
      location.href = await finish(files.length ? "folder" : "zip");
      return;
    } catch (e) {
      if (e instanceof Stop) showError(e.message);
      else if (e instanceof Offline) showError("The connection dropped and didn't come back. Tap Check and convert " +
                                               "when you're back online to carry on from where it stopped.");
      else if (e instanceof Gone) showError("The upload expired. Tap Check and convert to start it again.");
      else showError(`Something went wrong sending the files (${e.message || e}). Try again.`);
    }
    button.disabled = false;
    button.textContent = label;
  });
})();
