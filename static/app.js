(() => {
  const $ = (id) => document.getElementById(id);
  const KEY_STORE = "printed-to-text:api-key";

  const form = $("upload-form");
  const apiKey = $("api_key");
  const remember = $("remember_key");
  const formError = $("form-error");
  const submitBtn = $("submit-btn");

  const saved = localStorage.getItem(KEY_STORE);
  if (saved) { apiKey.value = saved; remember.checked = true; }

  let jobId = null;
  let pollTimer = null;

  const STATUS = {
    pending:    ["Waiting",    "bg-light-3 text-secondary"],
    processing: ["Processing", "bg-amber-light-2 text-amber-dark-1"],
    done:       ["Done",       "bg-green-light-2 text-green-dark-1"],
    error:      ["Error",      "bg-red-light-2 text-red-dark-1"],
    cancelled:  ["Cancelled",  "bg-light-3 text-muted"],
  };

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function show(el, on) { el.classList.toggle("hidden", !on); }

  function showFormError(msg) { formError.textContent = msg; show(formError, !!msg); }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    showFormError("");
    const file = $("zipfile").files[0];
    if (!file) return showFormError("Please choose a ZIP file.");

    if (remember.checked) localStorage.setItem(KEY_STORE, apiKey.value.trim());
    else localStorage.removeItem(KEY_STORE);

    const data = new FormData(form);
    submitBtn.disabled = true;

    // XHR gives us upload progress for large ZIPs
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/jobs");
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable) submitBtn.textContent = `Uploading… ${Math.round((ev.loaded / ev.total) * 100)}%`;
    };
    xhr.onload = () => {
      submitBtn.textContent = "Upload & transcribe";
      let res = {};
      try { res = JSON.parse(xhr.responseText); } catch { /* ignore */ }
      if (xhr.status !== 200) {
        submitBtn.disabled = false;
        return showFormError(res.error || `Upload failed (HTTP ${xhr.status}).`);
      }
      startJob(res.job_id);
    };
    xhr.onerror = () => {
      submitBtn.disabled = false;
      submitBtn.textContent = "Upload & transcribe";
      showFormError("Network error while uploading.");
    };
    xhr.send(data);
  });

  function startJob(id) {
    jobId = id;
    show($("job"), true);
    show($("download-btn"), false);
    show($("cancel-btn"), true);
    show($("job-error"), false);
    show($("preview-box"), false);
    $("rows").innerHTML = "";
    $("job").scrollIntoView({ behavior: "smooth" });
    poll();
  }

  async function poll() {
    clearTimeout(pollTimer);
    let data;
    try {
      const r = await fetch(`/api/jobs/${jobId}`);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      data = await r.json();
    } catch (err) {
      $("progress-text").textContent = `Lost contact with server (${err.message}). Retrying…`;
      pollTimer = setTimeout(poll, 3000);
      return;
    }
    render(data);
    if (data.status === "running") pollTimer = setTimeout(poll, 1500);
    else finish(data);
  }

  function render(d) {
    const pct = d.total ? Math.round((d.completed / d.total) * 100) : 0;
    $("bar").style.width = pct + "%";
    const ok = d.items.filter((i) => i.status === "done").length;
    const bad = d.items.filter((i) => i.status === "error").length;
    $("progress-text").textContent =
      `${d.completed} of ${d.total} photos processed (${pct}%) — ${ok} transcribed` + (bad ? `, ${bad} failed` : "");

    if (d.error) { $("job-error").textContent = d.error; show($("job-error"), true); }

    $("rows").innerHTML = d.items.map((it, idx) => {
      const [label, cls] = STATUS[it.status] || [it.status, ""];
      const rot = it.rotation === null || it.rotation === undefined ? "—" : (it.rotation ? `${it.rotation}°` : "No");
      const actions = it.status === "done"
        ? `<button class="button button-sm hover-bg-light-2" data-view="${idx}">View</button>
           <a class="button button-sm hover-bg-light-2" href="/api/jobs/${jobId}/txt/${idx}">TXT</a>`
        : (it.error ? `<div class="err text-red-dark-1">${esc(it.error)}</div>` : "");
      return `<tr class="border-top border-subtle">
        <td class="text-muted">${idx + 1}</td>
        <td>${esc(it.source)}</td>
        <td>${rot}</td>
        <td><span class="pill ${cls}">${label}</span></td>
        <td><div class="flex flex-gap-4 flex-items-center">${actions}</div></td>
      </tr>`;
    }).join("");
  }

  function finish(d) {
    submitBtn.disabled = false;
    show($("cancel-btn"), false);
    if (d.has_zip) {
      const a = $("download-btn");
      a.href = `/api/jobs/${jobId}/download`;
      show(a, true);
    }
    if (d.status === "cancelled") $("progress-text").textContent += " — cancelled.";
  }

  $("cancel-btn").addEventListener("click", async () => {
    if (!jobId) return;
    await fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" });
    $("progress-text").textContent = "Cancelling… photos already in progress will finish first.";
  });

  $("rows").addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-view]");
    if (!btn) return;
    const idx = btn.dataset.view;
    const r = await fetch(`/api/jobs/${jobId}/txt/${idx}?view=1`);
    $("preview").textContent = r.ok ? await r.text() : "Could not load the transcription.";
    $("preview-title").textContent = btn.closest("tr").children[1].textContent;
    show($("preview-box"), true);
    $("preview-box").scrollIntoView({ behavior: "smooth", block: "nearest" });
  });

  $("preview-close").addEventListener("click", () => show($("preview-box"), false));
})();
