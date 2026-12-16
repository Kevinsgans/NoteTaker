const $ = (id) => document.getElementById(id);
let modelEnabled = false, modelKnown = false, librarySignature = "", libraryRequest = 0, lastFocused = null;
let current = null,
  original = false,
  lastPage = null,
  cropping = false,
  points = [],
  cropImage;
let noticeTimer,
  editDirty = false;
$("metadata").oninput = () => {
  editDirty = true;
};
function notify(message) {
  ($("detail").open ? $("detail") : document.body).append($("notice"));
  $("notice").textContent = message;
  $("notice").style.display = "block";
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => ($("notice").style.display = "none"), 6000);
}
async function api(path, method = "GET", body) {
  const response = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    const error = await response
      .json()
      .catch(() => ({ detail: response.statusText }));
    throw Error(
      typeof error.detail === "string"
        ? error.detail
        : JSON.stringify(error.detail),
    );
  }
  return response.json();
}
function action(fn) {
  return async (event) => {
    if (event) event.preventDefault();
    try {
      await fn(event);
    } catch (error) {
      notify(error.message);
    }
  };
}
async function library() {
  const params = new URLSearchParams({ q: $("query").value });
  for (const [id, key] of [
    ["filter-course", "course"],
    ["after", "after"],
    ["before", "before"],
  ])
    if ($(id).value) params.set(key, $(id).value);
  const request = ++libraryRequest;
  const pages = await api("/api/pages?" + params);
  if (request !== libraryRequest) return;
  const signature = params.toString() + JSON.stringify(pages);
  if (signature === librarySignature) return;
  librarySignature = signature;
  $("count").textContent =
    `${pages.length} ${pages.length === 1 ? "page" : "pages"}`;
  $("pages").replaceChildren();
  if (!pages.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    const heading = document.createElement("h2");
    const message = document.createElement("p");
    const filtered = [...params.values()].some(v => v);
    heading.textContent = filtered ? "No matching pages" : "A home for your notes";
    message.textContent = filtered ? "Try another topic or clear your filters." : "Upload your first photo or use the camera. Your original page stays with you.";
    empty.append(heading, message);
    $("pages").append(empty);
  }
  for (const page of pages) {
    const card = document.createElement("button");
    card.className = "card";
    const image = document.createElement("img");
    image.src = `/api/pages/${page.id}/image/thumbnail?v=${page.generation}`;
    image.alt = "Note preview";
    image.loading = "lazy";
    const title = document.createElement("strong");
    title.textContent = page.effective_title || "Untitled page";
    const description = document.createElement("small");
    description.textContent = `${page.course} · ${page.created.slice(0, 10)} · ${page.inference_status}${page.duplicate_of ? " · Possible duplicate" : ""}`;
    card.append(image, title, description);
    card.onclick = action(() => openPage(page.id));
    $("pages").append(card);
  }
}
async function openPage(id) {
  if (current && current.id !== id && editDirty && !confirm("Discard unsaved changes?")) return;
  if (!$("detail").open) lastFocused = document.activeElement;
  editDirty = false;
  current = await api("/api/pages/" + id);
  original = false;
  cropping = false;
  points = [];
  $("detail").hidden = false;
  if (!$("detail").open) $("detail").showModal();
  $("page-image").hidden = false;
  $("crop-canvas").hidden = true;
  $("save-crop").hidden = true;
  $("crop-help").textContent = current.generation === 0 && current.metrics?.quality?.estimated_corners
    ? "Part of the page was outside the photo. Check the estimated crop against the original."
    : "";
  $("page-image").src =
    `/api/pages/${id}/image/corrected?v=${current.generation}`;
  $("original").textContent = "Show original";
  $("rotation-control").hidden = false;
  $("rotation").value = String(current.rotation);
  $("edit-title").value = current.effective_title;
  $("edit-tags").value = current.effective_tags.join(", ");
  $("edit-course").value = current.course;
  $("edit-description").value = current.description;
  renderPageStatus();
  $("close-detail").focus();
}
function renderPageStatus() {
  $("detail-heading").textContent = current.effective_title || "Untitled page";
  $("page-state").textContent = `${current.reviewed ? "Reviewed" : "Saved"}${current.duplicate_of ? " · Possible duplicate" : ""}`;
  const state = current.inference_status;
  const busy = state === "queued" || state === "running";
  $("retry").hidden = !modelEnabled || busy;
  $("ai-setup").hidden = modelEnabled || !modelKnown;
  if (!modelKnown) {
    $("ai-heading").textContent = "Checking suggestions";
    $("suggestions").textContent = "You can organize this page manually at any time.";
  } else if (!modelEnabled) {
    $("ai-heading").textContent = "Automatic suggestions are off";
    $("suggestions").textContent = "Your page is saved. Add a title and tags below, or enable a local model to suggest them.";
  } else if (busy) {
    $("ai-heading").textContent = state === "queued" ? "Suggestions queued" : "Reading your page…";
    $("suggestions").textContent = "Your original is already saved. You can keep browsing while this runs.";
  } else if (state === "completed") {
    $("ai-heading").textContent = "Suggestions ready";
    $("suggestions").textContent = current.proposed_title
      ? `${current.proposed_title}${current.proposed_tags.length ? ": " + current.proposed_tags.join(", ") : ""}`
      : "The model could not read enough to suggest a title. Try a clearer image or add your own.";
    $("retry").textContent = "Generate again";
  } else {
    $("ai-heading").textContent = state === "failed" ? "Suggestions need another try" : "Add automatic suggestions";
    $("suggestions").textContent = state === "failed" ? "Your page is safe. Check Device status, then try again or enter your own title and tags." : "Generate a title and topic tags from this page, then review them.";
    $("retry").textContent = state === "failed" ? "Try again" : "Generate suggestions";
  }
  $("metrics").textContent = JSON.stringify(
    { capture: current.metrics, inference: current.inference_metrics },
    null,
    2,
  );
}
$("settings").onsubmit = action(async () => {
  await api("/api/settings", "PUT", {
    course: $("course").value,
    auto_capture: $("automatic").checked,
  });
  notify("Capture settings applied");
});
async function capture(force) {
  $("capture").disabled = $("force").disabled = true;
  try {
    await api("/api/settings", "PUT", {
      course: $("course").value,
      auto_capture: $("automatic").checked,
    });
    const page = await api("/api/capture", "POST", { force });
    await library();
    await openPage(page.id);
    notify("Page saved. Metadata runs independently.");
  } finally {
    $("capture").disabled = $("force").disabled = false;
  }
}
$("capture").onclick = action(() => capture(false));
$("force").onclick = action(() => capture(true));
$("next").onclick = action(() => api("/api/replay/next", "POST"));
$("search").onsubmit = action(library);
function closeDetail(event) {
  if (event) event.preventDefault();
  if (editDirty && !confirm("Discard unsaved changes?")) return;
  document.body.append($("notice"));
  $("detail").close();
  $("detail").hidden = true;
  current = null;
  editDirty = false;
  if (lastFocused && lastFocused.isConnected) lastFocused.focus();
}
$("close-detail").onclick = closeDetail;
$("detail").addEventListener("cancel", closeDetail);
$("metadata").onsubmit = action(async () => {
  current = await api(`/api/pages/${current.id}/metadata`, "PUT", {
    title: $("edit-title").value,
    tags: $("edit-tags")
      .value.split(",")
      .map((x) => x.trim())
      .filter(Boolean),
    course: $("edit-course").value,
    description: $("edit-description").value,
  });
  editDirty = false;
  renderPageStatus();
  await library();
  notify("Changes saved");
});
$("retry").onclick = action(async () => {
  await api(`/api/pages/${current.id}/retry`, "POST");
  current = await api("/api/pages/" + current.id);
  renderPageStatus();
  notify("Suggestions queued");
});
$("rotation").onchange = action(async () => {
  const select = $("rotation");
  const id = current.id;
  select.disabled = $("crop").disabled = $("original").disabled = true;
  try {
    const page = await api(`/api/pages/${id}/rotation`, "PUT", { degrees: Number(select.value) });
    if (current?.id === id) {
      current = page;
      $("page-image").src = `/api/pages/${id}/image/corrected?v=${page.generation}`;
      renderPageStatus();
      if (!editDirty) {
        $("edit-title").value = page.effective_title;
        $("edit-tags").value = page.effective_tags.join(", ");
      }
      notify("Rotation saved");
    }
    await library();
  } finally {
    if (current) select.value = String(current.rotation);
    select.disabled = $("crop").disabled = $("original").disabled = false;
  }
});
$("original").onclick = () => {
  original = !original;
  $("rotation-control").hidden = original || cropping;
  $("page-image").src =
    `/api/pages/${current.id}/image/${original ? "original" : "corrected"}?v=${current.generation}`;
  $("original").textContent = original ? "Show corrected" : "Show original";
};
function drawCrop() {
  const canvas = $("crop-canvas"),
    ctx = canvas.getContext("2d");
  ctx.drawImage(cropImage, 0, 0);
  ctx.strokeStyle = "#e68322";
  ctx.fillStyle = "#e68322";
  ctx.lineWidth = Math.max(3, canvas.width / 250);
  ctx.beginPath();
  points.forEach((point, index) => {
    if (index) ctx.lineTo(...point);
    else ctx.moveTo(...point);
  });
  if (points.length === 4) ctx.closePath();
  ctx.stroke();
  points.forEach((p) => {
    ctx.beginPath();
    ctx.arc(...p, canvas.width / 100, 0, Math.PI * 2);
    ctx.fill();
  });
}
$("crop").onclick = action(async () => {
  points = [];
  cropImage = new Image();
  cropImage.src = `/api/pages/${current.id}/image/original`;
  await cropImage.decode();
  const canvas = $("crop-canvas");
  canvas.width = cropImage.naturalWidth;
  canvas.height = cropImage.naturalHeight;
  $("page-image").hidden = true;
  canvas.hidden = false;
  cropping = true;
  $("rotation-control").hidden = true;
  $("save-crop").hidden = true;
  $("crop-help").textContent =
    "Click the four page corners around the perimeter. Click again to restart.";
  drawCrop();
});
$("crop-canvas").onclick = (event) => {
  if (!cropping) return;
  if (points.length === 4) points = [];
  const canvas = $("crop-canvas"),
    rect = canvas.getBoundingClientRect();
  points.push([
    ((event.clientX - rect.left) * canvas.width) / rect.width,
    ((event.clientY - rect.top) * canvas.height) / rect.height,
  ]);
  drawCrop();
  $("save-crop").hidden = points.length !== 4;
};
$("save-crop").onclick = action(async () => {
  if (editDirty && !confirm("Save the crop and discard unsaved text changes?")) return;
  await api(`/api/pages/${current.id}/corners`, "PUT", { corners: points });
  await openPage(current.id);
  await library();
  notify("New crop saved; original preserved");
});
let tickCount = 0;
async function tick() {
  try {
    const status = await api("/api/status");
    $("next").hidden = status.camera_source !== "replay";
    const cameraReady = status.camera === "ready";
    $("capture").disabled = $("force").disabled = !cameraReady;
    $("camera-stop").disabled = !cameraReady;
    $("camera-tab").textContent = cameraReady ? "Camera on" : "Use camera";
    $("preview").hidden = !cameraReady;
    $("camera-status").textContent = status.camera + (status.resolution ? ` · ${status.resolution.join("×")}` : "");
    $("health").textContent =
      `Storage: ${status.storage} · Model: ${status.model}${status.error ? " · " + status.error : ""}${status.capture_error ? " · " + status.capture_error : ""}`;
    $("quality").textContent = !cameraReady
      ? "Upload a photo or start the camera"
      : status.capture_error
      ? "Capture failed — adjust the page or retry"
      : status.latched
        ? "Saved — remove the page before the next automatic capture"
        : status.quality
          ? `Sharpness ${status.quality.blur.toFixed(0)} · ${status.quality.acceptable ? "Hold steady" : status.quality.reasons.join(", ")}`
          : "Place one page on a contrasting surface";
    if (tickCount === 0) {
      $("course").value = status.course || "Unsorted";
      $("automatic").checked = !!status.auto_capture;
    }
    const response = status.camera === "ready" ? await fetch("/api/preview") : {ok: false};
    if (response.ok) {
      const bitmap = await createImageBitmap(await response.blob());
      const canvas = $("preview");
      canvas.width = bitmap.width;
      canvas.height = bitmap.height;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(bitmap, 0, 0);
      bitmap.close();
      if (status.corners) {
        ctx.strokeStyle = "#afdeb1";
        ctx.lineWidth = 3;
        ctx.beginPath();
        status.corners.forEach((p, i) =>
          i ? ctx.lineTo(...p) : ctx.moveTo(...p),
        );
        ctx.closePath();
        ctx.stroke();
      }
    }
    if (status.last_page !== lastPage) {
      lastPage = status.last_page;
      await library();
    }
    if (++tickCount % 8 === 0) {
      await library();
      if (current) {
        const pageId = current.id;
        const refreshed = await api("/api/pages/" + pageId);
        if (!current || current.id !== pageId || refreshed.generation < current.generation) { setTimeout(tick, 600); return; }
        if (refreshed.generation !== current.generation && !original && !cropping) {
          $("page-image").src = `/api/pages/${pageId}/image/corrected?v=${refreshed.generation}`;
          $("rotation").value = String(refreshed.rotation);
        }
        current = refreshed;
        renderPageStatus();
        if (!editDirty) {
          $("edit-title").value = current.effective_title;
          $("edit-tags").value = current.effective_tags.join(", ");
        }
      }
    }
  } catch (error) {
    $("camera-status").textContent = "Connection unavailable";
  }
  setTimeout(tick, 600);
}
library().catch((error) => notify(error.message));
tick();

let uploadEventId = crypto.randomUUID();
$("upload-file").onchange = () => {
  uploadEventId = crypto.randomUUID();
  $("upload-force").hidden = true;
  $("upload-message").textContent = "";
  $("file-label").textContent = $("upload-file").files[0]?.name || "Choose a photo";
};
async function uploadPhoto(force = false) {
  const file = $("upload-file").files[0];
  if (!file) throw Error("Choose a photo first");
  if (file.size > 25 * 1024 * 1024) throw Error("Export a photo smaller than 25 MiB");
  const data = new FormData();
  data.append("image", file);
  data.append("course", $("course").value);
  data.append("event_id", uploadEventId);
  data.append("force", String(force));
  $("upload-button").disabled = $("upload-force").disabled = true;
  $("upload-progress").hidden = false;
  $("upload-message").textContent = "Uploading…";
  try {
    const page = await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/import");
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) $("upload-progress").value = event.loaded / event.total * 100;
      };
      xhr.upload.onload = () => { $("upload-message").textContent = "Processing and saving…"; };
      xhr.onload = () => {
        let body;
        try { body = JSON.parse(xhr.responseText); }
        catch { reject(Error("Unexpected response; check saved pages before retrying")); return; }
        if (xhr.status >= 200 && xhr.status < 300) resolve(body);
        else {
          $("upload-force").hidden = !(xhr.status === 422 && /No page found|Capture rejected/.test(body.detail));
          reject(Error(body.detail || "Upload failed"));
        }
      };
      xhr.onerror = () => reject(Error("Connection lost; retry uses the same save ID"));
      xhr.send(data);
    });
    $("upload-message").textContent = "Saved. AI metadata is processed separately.";
    $("upload-force").hidden = true;
    await library();
    await openPage(page.id);
  } catch (error) {
    $("upload-message").textContent = error.message;
    throw error;
  } finally {
    $("upload-button").disabled = $("upload-force").disabled = false;
    $("upload-progress").hidden = true;
  }
}
$("upload-form").onsubmit = action(() => uploadPhoto(false));
$("upload-force").onclick = action(() => uploadPhoto(true));
$("camera-start").onclick = action(() => api("/api/camera/start", "POST"));
$("camera-stop").onclick = action(() => api("/api/camera/stop", "POST"));

function selectInput(mode) {
  const camera = mode === "camera";
  $("upload-panel").hidden = camera;
  $("camera-panel").hidden = !camera;
  $("upload-tab").setAttribute("aria-pressed", String(!camera));
  $("camera-tab").setAttribute("aria-pressed", String(camera));
}
$("upload-tab").onclick = () => selectInput("upload");
$("camera-tab").onclick = () => selectInput("camera");
for (const name of ["dragenter", "dragover"]) $("drop-zone").addEventListener(name, event => {
  event.preventDefault(); $("drop-zone").classList.add("dragging");
});
$("drop-zone").addEventListener("dragleave", () => $("drop-zone").classList.remove("dragging"));
$("drop-zone").addEventListener("drop", event => {
  event.preventDefault(); $("drop-zone").classList.remove("dragging");
  if (event.dataTransfer.files.length !== 1) { notify("Choose one photo at a time"); return; }
  $("upload-file").files = event.dataTransfer.files;
  $("upload-file").dispatchEvent(new Event("change"));
});
api("/api/models").then(models => {
  modelEnabled = models.some(model => model.enabled);
  modelKnown = true;
  if (current) renderPageStatus();
}).catch(() => notify("Could not check the local model. Saved pages remain available."));
