"""
Generative UI for the recording flow -- the official MCP Apps pattern
(spec 2026-01-26, io.modelcontextprotocol/ui extension), not the earlier
"legacy" MCP-UI pattern.

How this differs from the first attempt (kept in git history):
  - The first attempt returned an embedded resource directly inside a
    tool's own CallTool result, and used a hand-rolled postMessage shape
    (`{type:'tool', messageId, payload:{...}}`). That's the community
    "MCP-UI" convention, not the spec Claude desktop implements.
  - This version follows the real MCP Apps wire protocol: the tool just
    carries `_meta.ui.resourceUri` pointing at a *separate* `ui://`
    resource (registered once, read via resources/read), and the HTML
    inside that resource talks to the host with proper JSON-RPC 2.0
    messages over postMessage: a `ui/initialize` handshake, a
    `ui/notifications/initialized` notification, then `tools/call`
    requests to invoke start_recording/stop_recording -- the same method
    names a normal MCP client would use, just proxied through the host
    instead of a direct connection. Full spec:
    https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx

    We hand-roll this JSON-RPC layer in plain JS rather than pulling in
    the official @modelcontextprotocol/ext-apps npm package, because that
    package is normally loaded from a CDN or bundled with Vite, and
    Claude desktop's iframe CSP blocks external script loading outright --
    the HTML has to be fully self-contained. The wrapper SDK is a
    convenience, not a requirement; implementing the protocol directly
    keeps this a single dependency-free file.

For start_recording/stop_recording to be callable from inside the iframe
(not just by the model), they must carry `visibility: ["app", "model"]`
in their own `_meta.ui` -- see server.py. Visibility is a host-side
routing hint, not a security boundary: the same auth rules apply either
way, nothing about the vault's human-only boundary changes.
"""

RECORDING_UI_URI = "ui://agentpath/recording-form.html"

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
  #initStatus { font-size: 12px; color: #999; margin-bottom: 10px; }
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

  <div id="initStatus">Connecting to host...</div>

  <div id="formSection" class="section">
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
(function () {
  "use strict";

  // -- Minimal JSON-RPC 2.0 over postMessage, per the MCP Apps spec -------
  var nextId = 1;
  var pending = {};

  function send(obj) {
    window.parent.postMessage(obj, "*");
  }

  function request(method, params) {
    return new Promise(function (resolve, reject) {
      var id = nextId++;
      pending[id] = { resolve: resolve, reject: reject };
      send({ jsonrpc: "2.0", id: id, method: method, params: params || {} });
    });
  }

  function notify(method, params) {
    send({ jsonrpc: "2.0", method: method, params: params || {} });
  }

  window.addEventListener("message", function (event) {
    var msg = event.data;
    if (!msg || msg.jsonrpc !== "2.0") return;
    if (msg.id !== undefined && msg.id !== null && pending[msg.id]) {
      var p = pending[msg.id];
      delete pending[msg.id];
      if (msg.error) p.reject(msg.error);
      else p.resolve(msg.result);
      return;
    }
    // Host -> view notifications (tool-input, host-context-changed, resource
    // teardown, etc.) are ignored here -- this form has no use for them.
  });

  function callTool(name, args) {
    return request("tools/call", { name: name, arguments: args || {} }).then(function (result) {
      if (result && result.isError) {
        var text = (result.content && result.content[0] && result.content[0].text) || "Tool call failed";
        throw new Error(text);
      }
      if (result && result.structuredContent) return result.structuredContent;
      // Fall back to parsing the first text content block as JSON.
      var text2 = result && result.content && result.content[0] && result.content[0].text;
      if (text2) {
        try { return JSON.parse(text2); } catch (e) { return { raw: text2 }; }
      }
      return result || {};
    });
  }

  // -- App bootstrap --------------------------------------------------------
  function show(sectionId) {
    var sections = document.querySelectorAll(".section");
    for (var i = 0; i < sections.length; i++) sections[i].classList.remove("active");
    document.getElementById(sectionId).classList.add("active");
  }

  function init() {
    return request("ui/initialize", {
      protocolVersion: "2026-01-26",
      appCapabilities: {},
      clientInfo: { name: "AgentPath Recorder", version: "1.0.0" }
    }).then(function () {
      notify("ui/notifications/initialized", {});
      document.getElementById("initStatus").style.display = "none";
      show("formSection");
    });
  }

  var activeFlowName = "";

  function wireButtons() {
    var startBtn = document.getElementById("startBtn");
    startBtn.addEventListener("click", function () {
      var flowName = document.getElementById("flowName").value.trim();
      var startUrl = document.getElementById("startUrl").value.trim();
      var statusEl = document.getElementById("formStatus");
      if (!flowName || !startUrl) {
        statusEl.innerHTML = '<span class="err">Both fields are required.</span>';
        return;
      }
      startBtn.disabled = true;
      statusEl.textContent = "Starting recorder...";
      callTool("start_recording", { flow_name: flowName, start_url: startUrl })
        .then(function (result) {
          startBtn.disabled = false;
          if (result.status === "already_recording") {
            statusEl.innerHTML = '<span class="err">' + result.message + '</span>';
            return;
          }
          activeFlowName = flowName;
          document.getElementById("flowNameLabel").textContent = flowName;
          show("recordingSection");
        })
        .catch(function (err) {
          startBtn.disabled = false;
          statusEl.innerHTML = '<span class="err">' + (err && err.message ? err.message : String(err)) + '</span>';
        });
    });

    var stopBtn = document.getElementById("stopBtn");
    stopBtn.addEventListener("click", function () {
      stopBtn.disabled = true;
      document.getElementById("recordingStatus").textContent = "Stopping and processing recording...";
      callTool("stop_recording", { flow_name: activeFlowName })
        .then(function (result) {
          stopBtn.disabled = false;
          renderResult(result);
          show("resultSection");
        })
        .catch(function (err) {
          stopBtn.disabled = false;
          document.getElementById("recordingStatus").innerHTML =
            '<span class="err">' + (err && err.message ? err.message : String(err)) + '</span>';
        });
    });

    document.getElementById("resetBtn").addEventListener("click", function () {
      document.getElementById("flowName").value = "";
      document.getElementById("startUrl").value = "";
      document.getElementById("formStatus").textContent = "";
      show("formSection");
    });
  }

  function renderResult(result) {
    var titleEl = document.getElementById("resultTitle");
    var bodyEl = document.getElementById("resultBody");
    bodyEl.innerHTML = "";

    if (!result || result.status === "empty_recording") {
      titleEl.innerHTML = '<span class="err">No steps captured</span>';
      bodyEl.innerHTML = "<p>" + ((result && result.message) || "The recording had no steps.") + "</p>";
      return;
    }

    titleEl.innerHTML = '<span class="ok">Recorded ' + result.step_count + ' step(s)</span>';
    var html = "<p>Saved to <code>" + result.flow_path + "</code></p>";

    if (result.secrets_detected && result.secrets_detected.length) {
      html += "<p style='margin-top:14px;'><strong>Before this flow can run</strong>, set each of these yourself, directly in your own terminal (never here):</p>";
      result.secrets_detected.forEach(function (s) {
        var setLine = "python set_secret.py " + s.vault_var;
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

  wireButtons();
  init().catch(function (err) {
    document.getElementById("initStatus").innerHTML =
      '<span class="err">Could not connect to host: ' + (err && err.message ? err.message : String(err)) + '</span>';
  });
})();
</script>
</body>
</html>
"""
