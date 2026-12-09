// 面板网络层：优先走宿主插件页 bridge（沙箱 iframe 内 fetch 会被跨源阻断），
// 直连 /api/v1/plugins/extensions 仅作为独立打开页面时的兜底。
const FALLBACK_PLUGIN = "astrbot_plugin_persona_completion";
function detectPlugin() {
  const match = window.location.pathname.match(/\/plugins\/([^/]+)\/views\//);
  return match ? decodeURIComponent(match[1]) : FALLBACK_PLUGIN;
}
const PLUGIN = detectPlugin();
const API_BASES = ["/api/v1/plugins/extensions/" + PLUGIN + "/", "/api/plug/" + PLUGIN + "/"];
const BRIDGE_WAIT_MS = 2500;
let bridgeReady = null;

function bridge() {
  return window.AstrBotPluginView || window.AstrBotPluginPage || null;
}

// 首帧 context（含 session）到达后 bridge 才会受理请求，因此等一次 ready，超时则降级为直连。
// 注意：ready() resolve 的是「首帧 context 元数据」，不是 bridge 本身，必须再返回 view 才能调 apiGet。
function waitBridge() {
  const view = bridge();
  if (!view || typeof view.ready !== "function") return Promise.resolve(null);
  if (!bridgeReady) {
    bridgeReady = Promise.race([
      Promise.resolve()
        .then(function () { return view.ready(); })
        .then(function () { return view; })
        .catch(function () { return null; }),
      new Promise(function (resolve) { setTimeout(function () { resolve(null); }, BRIDGE_WAIT_MS); }),
    ]);
  }
  return bridgeReady;
}

// bridge 的 endpoint 不允许问号，查询串必须拆成 params。
function splitPath(path) {
  const index = path.indexOf("?");
  if (index < 0) return { endpoint: path, params: {} };
  const params = {};
  path.slice(index + 1).split("&").forEach(function (pair) {
    if (!pair) return;
    const at = pair.indexOf("=");
    const key = at < 0 ? pair : pair.slice(0, at);
    const value = at < 0 ? "" : pair.slice(at + 1);
    try {
      params[decodeURIComponent(key)] = decodeURIComponent(value);
    } catch (err) {
      params[key] = value;
    }
  });
  return { endpoint: path.slice(0, index), params: params };
}

// 两种通道的信封不同，这里统一成 {ok, data} 形态后再取 data。
function unwrap(payload, statusCode) {
  if (payload && typeof payload.ok === "boolean") {
    if (!payload.ok) throw new Error(payload.error || ("HTTP " + statusCode));
    return payload.data;
  }
  return payload;
}

function describe(err) {
  if (!err) return "未知错误";
  const code = err.code ? "[" + err.code + "] " : "";
  return code + String(err.message || err);
}

// 通道诊断：把每条通道各自的失败原因拼进错误信息，便于用户一次复制完整现场。
function combine(bridgeError, directErrors) {
  const detail = [];
  if (bridgeError) detail.push("宿主桥：" + describe(bridgeError));
  if (directErrors.length) detail.push("直连：" + directErrors.join("；"));
  return detail.join(" ｜ ") || "请求失败";
}

async function request(method, path, body) {
  const parts = splitPath(path);
  const view = await waitBridge();
  let bridgeError = null;
  if (!bridge()) {
    bridgeError = new Error("window.AstrBotPluginView 未定义（宿主桥脚本未加载）");
  } else if (!view) {
    bridgeError = new Error("ready() 超时（未收到宿主首帧 context）");
  } else if (method === "DELETE") {
    bridgeError = new Error("宿主桥不支持 DELETE，应改用 POST 孪生路由");
  } else {
    let payload;
    let delivered = false;
    try {
      payload = method === "GET"
        ? await view.apiGet(parts.endpoint, parts.params)
        : await view.apiPost(parts.endpoint, body || {});
      delivered = true;
    } catch (err) {
      bridgeError = err;
    }
    // 请求已送达宿主并拿到响应：业务错误直接抛，不再走直连重试。
    if (delivered) return unwrap(payload, 200);
  }
  const directErrors = [];
  for (const base of API_BASES) {
    try {
      const response = await fetch(base + path, {
        method: method, credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      const payload = await response.json().catch(function () { return null; });
      if (payload && typeof payload.ok === "boolean") return unwrap(payload, response.status);
      if (!response.ok) throw new Error("HTTP " + response.status);
      return payload;
    } catch (err) {
      directErrors.push(describe(err) + "（" + base + "）");
    }
  }
  throw new Error(combine(bridgeError, directErrors));
}

export function apiGet(path) {
  return request("GET", path);
}

export function apiPost(path, body) {
  return request("POST", path, body || {});
}
