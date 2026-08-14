const LOOPBACK_HOSTNAMES = new Set(["localhost", "127.0.0.1", "::1"]);
const SERVICE_PROTOCOLS = new Set(["http:", "https:", "ws:", "wss:"]);
const HTTP_PROTOCOLS = new Set(["http:", "https:"]);
const DEPLOYMENT_MODES = new Set(["auto", "local", "server"]);

export function normalizeHostname(hostname) {
  return String(hostname || "")
    .trim()
    .toLowerCase()
    .replace(/^\[|\]$/g, "")
    .replace(/\.$/, "");
}

export function isLoopbackHostname(hostname) {
  return LOOPBACK_HOSTNAMES.has(normalizeHostname(hostname));
}

export function requireDeploymentMode(value, fallback = "auto") {
  const mode = String(value || fallback)
    .trim()
    .toLowerCase();
  if (!DEPLOYMENT_MODES.has(mode)) {
    throw new Error(
      `FQMA_DEPLOYMENT_MODE 仅支持 auto、local 或 server（当前值：${mode || "空"}）`,
    );
  }
  return mode;
}

function locationOrigin(locationLike) {
  if (locationLike?.origin && locationLike.origin !== "null") {
    return String(locationLike.origin);
  }

  const protocol = locationLike?.protocol || "http:";
  const hostname = normalizeHostname(locationLike?.hostname);
  const renderedHostname = hostname.includes(":") ? `[${hostname}]` : hostname;
  const port = locationLike?.port ? `:${locationLike.port}` : "";
  return `${protocol}//${renderedHostname}${port}`;
}

function protocolFamily(protocol) {
  if (protocol === "http:" || protocol === "ws:") return "plain";
  if (protocol === "https:" || protocol === "wss:") return "secure";
  return "invalid";
}

function effectivePort(url) {
  if (url.port) return url.port;
  return protocolFamily(url.protocol) === "secure" ? "443" : "80";
}

function isSameServiceOrigin(targetUrl, pageUrl) {
  return (
    normalizeHostname(targetUrl.hostname) === normalizeHostname(pageUrl.hostname) &&
    effectivePort(targetUrl) === effectivePort(pageUrl) &&
    protocolFamily(targetUrl.protocol) === protocolFamily(pageUrl.protocol)
  );
}

export function inspectServiceTarget(target, locationLike) {
  const rawTarget = String(target || "").trim();

  try {
    const pageUrl = new URL(locationOrigin(locationLike));
    const resolved = new URL(rawTarget || pageUrl.href, pageUrl);
    const hostname = normalizeHostname(resolved.hostname);
    const validProtocol = SERVICE_PROTOCOLS.has(resolved.protocol);
    return {
      hostname: hostname || "未知主机",
      protocol: resolved.protocol,
      resolvedUrl: resolved.href,
      valid: validProtocol,
      loopback: validProtocol && isLoopbackHostname(hostname),
      sameOrigin: validProtocol && isSameServiceOrigin(resolved, pageUrl),
    };
  } catch {
    return {
      hostname: "无效地址",
      protocol: "",
      resolvedUrl: rawTarget,
      valid: false,
      loopback: false,
      sameOrigin: false,
    };
  }
}

export function requireLoopbackServiceUrl(target, label = "服务地址") {
  const rawTarget = String(target || "").trim();
  if (!/^[a-z][a-z\d+.-]*:\/\//i.test(rawTarget)) {
    throw new Error(`${label} 必须是指向本机回环地址的绝对 URL`);
  }

  const inspected = inspectServiceTarget(rawTarget, {
    origin: "http://127.0.0.1/",
  });
  if (!inspected.loopback) {
    throw new Error(
      `${label} 禁止把 Vite 代理指向外部 Python（当前目标：${inspected.hostname}）；请使用 localhost 或 127.0.0.1`,
    );
  }
  return rawTarget;
}

export function getQueryRuntimeGuard(locationLike, options = {}) {
  const {
    deploymentMode = "auto",
    localWorkspaceUrl = "http://127.0.0.1:9097/",
    apiBaseUrl = "/api",
    socketBaseUrl = locationOrigin(locationLike),
  } = options;

  let configuredMode;
  try {
    configuredMode = requireDeploymentMode(deploymentMode);
  } catch {
    configuredMode = "invalid";
  }

  const hostname = normalizeHostname(locationLike?.hostname);
  const mode =
    configuredMode === "auto"
      ? isLoopbackHostname(hostname)
        ? "local"
        : "server"
      : configuredMode;
  const apiTarget = inspectServiceTarget(apiBaseUrl, locationLike);
  const socketTarget = inspectServiceTarget(socketBaseUrl, locationLike);
  const pageAllowed =
    mode === "local"
      ? isLoopbackHostname(hostname)
      : mode === "server" && Boolean(hostname);
  const apiAllowed =
    HTTP_PROTOCOLS.has(apiTarget.protocol) &&
    (mode === "local" ? apiTarget.loopback : mode === "server" && apiTarget.sameOrigin);
  const socketAllowed =
    socketTarget.valid &&
    (mode === "local"
      ? socketTarget.loopback
      : mode === "server" && socketTarget.sameOrigin);
  const allowed =
    mode !== "invalid" && pageAllowed && apiAllowed && socketAllowed;

  let message =
    mode === "server"
      ? "正式部署页面与同源 Python 查询服务已就绪"
      : "本地查询工作台与本地 Python 服务已就绪";
  if (mode === "invalid") {
    message = "部署模式配置无效，已按失败闭锁策略阻止查询。";
  } else if (!pageAllowed) {
    message = `当前页面来自 ${hostname || "未知主机"}，不符合 ${mode} 模式的页面边界。`;
  } else if (!apiAllowed) {
    message =
      mode === "server"
        ? `当前 API 指向 ${apiTarget.hostname}，正式部署只允许页面同源 API。`
        : `当前 API 指向 ${apiTarget.hostname}，本地模式只允许本机 Python。`;
  } else if (!socketAllowed) {
    message =
      mode === "server"
        ? `当前实时通道指向 ${socketTarget.hostname}，正式部署只允许页面同源通道。`
        : `当前实时通道指向 ${socketTarget.hostname}，本地模式只允许本机 Python。`;
  }

  return {
    allowed,
    configuredMode,
    deploymentMode: mode,
    isServerMode: mode === "server",
    hostname: hostname || "未知主机",
    pageAllowed,
    apiAllowed,
    socketAllowed,
    apiTarget,
    socketTarget,
    localWorkspaceUrl,
    showLocalRecoveryLink: mode === "local" && !allowed,
    message: allowed
      ? message
      : `${message}${mode === "local" ? ` 请改用 ${localWorkspaceUrl}` : ""}`,
  };
}
