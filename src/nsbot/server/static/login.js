(() => {
  // 边缘节点回源时可能不传访问协议。公网登录页先切换到 HTTPS。
  if (location.protocol === "http:" && !window.isSecureContext) {
    const secure = new URL(location.href);
    secure.protocol = "https:";
    location.replace(secure);
    return;
  }
  const form = document.querySelector("form");
  const password = document.querySelector("#password");
  const reveal = document.querySelector("#reveal");
  const error = document.querySelector("#error");
  const submit = document.querySelector(".submit");

  reveal.addEventListener("click", () => {
    const show = password.type === "password";
    password.type = show ? "text" : "password";
    reveal.setAttribute("aria-pressed", String(show));
    reveal.setAttribute("aria-label", show ? "隐藏口令" : "显示口令");
    password.focus();
  });
  password.addEventListener("input", () => {
    error.hidden = true;
    password.removeAttribute("aria-invalid");
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    submit.querySelector("span").textContent = "登录中…";
    try {
      const response = await fetch("./api/login", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: password.value, remember: document.querySelector("#remember").checked }),
      });
      const result = await response.json();
      if (response.ok && result.ok) {
        password.value = "";
        location.replace("./" + location.hash);
        return;
      }
      error.textContent = result.detail || "登录失败，请重试";
      if (response.status === 401) {
        password.setAttribute("aria-invalid", "true");
        password.select();
      }
    } catch {
      error.textContent = "无法连接控制台，请稍后重试";
    }
    error.hidden = false;
    submit.disabled = false;
    submit.querySelector("span").textContent = "登录";
  });
})();
