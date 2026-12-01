"""
Generative UI for the recording flow (MCP-UI / MCP Apps pattern).

Returns a self-contained HTML resource that:
  1. Asks for a flow name + start URL, with a Start Recording button.
  2. On Start, calls the start_recording tool itself (via the standard
     MCP-UI postMessage protocol -- window.parent.postMessage({type:'tool',
     payload:{toolName, params}})), no agent round-trip required.
  3. Once recording has started, swaps to a Stop Recording button.
  4. On Stop, calls stop_recording the same way and renders the result,
     including which vault entries (if any) still need to be set -- never
     a secret value, only variable names.

This file only builds presentation (HTML/JS). All business logic still
lives in recorder.py/runner.py/vault.py exactly as before -- the UI is a
thin, optional front end over the same tools, which remain directly
callable by an agent with no UI involved at all.
"""

RECORDING_UI_HTML = """
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8" />
<style>
  :root { color-scheme: light dark; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
    margin: 0; padding: 20px; color: #1a1a1a; background: #ffffff;
  }
  h2 { margin: 0 0 4px 0; font-size: 17px; }
  p.sub { margin: 0 0 18px 0; color: #666; font-size: 13px; }
  label { display: block; font-size: 12px; font-weight: 600; color: #444; margin: 14px 0 4px; }
  input[type=text], input[type=url] {
    width: 100%; box-sizing: border-box; padding: 9px 10px; font-size: 14px;
    border: 1px solid #d0d0d5; border-radius: 8px; outline: none;
  }
  input:focus { border-color: #6a5acd; }
  button {
    margin-top: 18px; width: 100%; padding: 11px; font-size: 14px; font-weight: 600;
    border: none; border-radius: 8px; cursor: pointer; color: #fff;
  }
  button#startBtn { background: #6a5acd; }
  button#stopBtn { background: #d9534f; }
  button#resetBtn { background: #555; margin-top: 10px; }
  button:disabled { opacity: 0.55; cursor: default; }
  #status { margin-top: 12px; font-size: 13px; color: #555; min-height: 18px; }
  .section { display: none; }
  .section.active { display: block; }
  .hint {
    margin-top: 16px; padding: 12px; background: #f6f5fb; border-radius: 8px;
    font-size: 12.5px; color: #4a4a55; line-height: 1.5;
  }
  .ok { color: #1a7a34; } .err { color: #c0392b; }
  pre {
    background: #f4f4f6; padding: 10px; border-radius: 8px; font-size: 11.5px;
    overflow-x: auto; white-space: pre-wrap; word-break: break-word;
  }
  .secret-row { font-size: 12.5px; margin: 6px 0; padding: 8px 10px; background: #fff7e6;
    border-radius: 6px; border: 1px solid #f0d9a0; }
  code { background: #eee; padding: 1px 5px; border-radius: 4px; }
</style>
</head>
<body>

  <div id="formSection" class="section active">
    <h2>Record a browser flow</h2>
    <p class="sub">Opens a real, visible browser on this machine. Log in and click through by hand -- nothing typed here is a secret.</p>
    <label for="flowName">Flow name</label>
    <input id="flowName" type="text" placeholder="e.g. hbl_statement" />
    <label for="startUrl">Start URL</label>
    <input id="startUrl" type="url" placeholder="https://example.com" />
    <button id="startBtn">Start Recording</button>
    <div id="formStatus" class="status"></div>
  </div>

  <div id="recordingSection" class="section">
    <h2>Recording in progress</h2>
    <p class="sub">A Chromium window with the Playwright Inspector should now be open on this machine for <strong><span id="flowNameLabel"></span></strong>.</p>
    <div class="hint">Perform the login, navigation, and download steps you want captured in that window. Click Stop when you're done -- no need to close the browser yourself first.</div>
    <button id="stopBtn">Stop Recording</button>
    <div id="recordingStatus" class="status"></div>
  </div>

  <div id="resultSection" class="section">
    <h2 id="resultTitle">Recording saved</h2>
    <div id="resultBody"></div>
    <button id="resetBtn">Record another flow</button>
  </div>

<script>
  const pending = new Map();
  let counter = 0;
  let activeFlowName = "";

  function show(sectionId) {
    document.querySelectorAll(".section").forEach(s => s.classList.remove("active"));
    document.getElementById(sectionId).classList.add("active");
  }

  function callTool(toolName, params, onResult) {
    const messageId = "agentpath-" + Date.now() + "-" + (++counter);
    pending.set(messageId, onResult);
    window.parent.postMessage({
      type: "tool",
      messageId,
      payload: { toolName, params }
    }, "*");
    return messageId;
  }

  window.addEventListener("message", (event) => {
    const msg = event.data;
    if (!msg || !msg.messageId || !pending.has(msg.messageId)) return;
    if (msg.type === "ui-message-response") {
      const cb = pending.get(msg.messageId);
      pending.delete(msg.messageId);
      if (msg.payload && msg.payload.error) {
        cb({ error: msg.payload.error });
      } else {
        cb(msg.payload ? msg.payload.response : null);
      }
    }
  });

  const startBtn = document.getElementById("startBtn");
  startBtn.addEventListener("click", () => {
    const flowName = document.getElementById("flowName").value.trim();
    const startUrl = document.getElementById("startUrl").value.trim();
    const statusEl = document.getElementById("formStatus");
    if (!flowName || !startUrl) {
      statusEl.innerHTML = '<span class="err">Both fields are required.</span>';
      return;
    }
    startBtn.disabled = true;
    statusEl.textContent = "Starting recorder...";
    callTool("start_recording", { flow_name: flowName, start_url: startUrl }, (result) => {
      startBtn.disabled = false;
      if (!result || result.error) {
        statusEl.innerHTML = '<span class="err">' +
          (result && result.error ? JSON.stringify(result.error) : "Failed to start.") + '</span>';
        return;
      }
      if (result.status === "already_recording") {
        statusEl.innerHTML = '<span class="err">' + result.message + '</span>';
        return;
      }
      activeFlowName = flowName;
      document.getElementById("flowNameLabel").textContent = flowName;
      show("recordingSection");
    });
  });

  const stopBtn = document.getElementById("stopBtn");
  stopBtn.addEventListener("click", () => {
    stopBtn.disabled = true;
    document.getElementById("recordingStatus").textContent = "Stopping and processing recording...";
    callTool("stop_recording", { flow_name: activeFlowName }, (result) => {
      stopBtn.disabled = false;
      renderResult(result);
      show("resultSection");
    });
  });

  function renderResult(result) {
    const titleEl = document.getElementById("resultTitle");
    const bodyEl = document.getElementById("resultBody");
    bodyEl.innerHTML = "";

    if (!result || result.error) {
      titleEl.innerHTML = '<span class="err">Something went wrong</span>';
      bodyEl.innerHTML = "<pre>" + JSON.stringify(result && result.error ? result.error : result, null, 2) + "</pre>";
      return;
    }

    if (result.status === "empty_recording") {
      titleEl.innerHTML = '<span class="err">No steps captured</span>';
      bodyEl.innerHTML = "<p>" + result.message + "</p>";
      return;
    }

    titleEl.innerHTML = '<span class="ok">Recorded ' + result.step_count + ' step(s)</span>';
    let html = "<p>Saved to <code>" + result.flow_path + "</code></p>";

    if (result.secrets_detected && result.secrets_detected.length) {
      html += "<p style='margin-top:14px;'><strong>Before this flow can run</strong>, set each of these yourself, directly in your own terminal (never here):</p>";
      result.secrets_detected.forEach(s => {
        const setLine = "python set_secret.py " + s.vault_var;
        html += '<div class="secret-row"><strong>' + s.field + '</strong> &rarr; <code>' + s.vault_var + '</code>' +
          (s.already_in_vault ? ' <span class="ok">(already set)</span>' : ' <span class="err">(not set yet)</span>') +
          '<br/><code>' + setLine + '</code></div>';
      });
    }

    if (result.warnings && result.warnings.length) {
      html += "<p style='margin-top:14px;' class='err'>" + result.warnings.join("<br/>") + "</p>";
    }

    bodyEl.innerHTML = html;
  }

  document.getElementById("resetBtn").addEventListener("click", () => {
    document.getElementById("flowName").value = "";
    document.getElementById("startUrl").value = "";
    document.getElementById("formStatus").textContent = "";
    show("formSection");
  });
</script>
</body>
</html>
"""
