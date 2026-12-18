function mountShortcut(parent, send) {
  const button = parent.querySelector(".capture-shortcut");
  const input = parent.querySelector(".capture-input");
  const control = parent.querySelector(".capture-control");
  const iphone = /iPhone|iPod/i.test(navigator.userAgent);
  if (!iphone || location.protocol !== "https:") return () => {};
  const indicator = parent.querySelector(".shortcut-indicator");
  const key = "txp-routes-scan-ticket-v1";
  const preparedKey = key + "-prepared";
  let alive = true, issuing = false, polling = false, prepared = null, pending = null;
  try {
    pending = JSON.parse(sessionStorage.getItem(key));
    prepared = JSON.parse(sessionStorage.getItem(preparedKey));
  } catch {}
  input.hidden = true;
  button.hidden = false;
  function show(message, processing = false) {
    indicator.textContent = message;
    indicator.hidden = !message;
    control.classList.toggle("is-processing", processing);
    control.setAttribute("aria-busy", String(processing));
  }
  function save(ticket) {
    pending = ticket;
    try {
      if (ticket) sessionStorage.setItem(key, JSON.stringify(ticket));
      else sessionStorage.removeItem(key);
    } catch {}
  }
  async function prepare() {
    if (issuing || !alive || pending || prepared?.expires > Date.now()) return;
    issuing = true;
    try {
      const result = await fetch("/txp-scan/new", {method:"POST",
        headers:{"X-TXP-Scan":"1"}, cache:"no-store"});
      if (!result.ok) throw Error();
      const ticket = await result.json();
      if (!alive) return;
      prepared = {...ticket, expires: Date.now() + (ticket.expires_in - 3) * 1000};
      try { sessionStorage.setItem(preparedKey, JSON.stringify(prepared)); } catch {}
      show("");
    } catch { if (alive) show("TXP Scan unavailable. Tap to retry."); }
    finally { issuing = false; }
  }
  async function check() {
    if (!alive || !pending || polling || document.hidden) return;
    if (pending.sentAt && Date.now() - pending.sentAt < 12000) return;
    if (Date.now() >= pending.expires) {
      save(null);
      show("Scan expired. Tap the camera to try again.");
      return;
    }
    polling = true;
    const token = pending.token;
    try {
      const reply = await fetch("/txp-scan/result/" + encodeURIComponent(token), {cache:"no-store"});
      if (!alive || pending?.token !== token) return;
      if (reply.status === 404) {
        const sent = pending.sentAt;
        save(null);
        show(sent ? "" : "Scan expired. Tap the camera to try again.");
        prepare();
      } else if (reply.ok && (await reply.json()).ready && alive && pending?.token === token) {
        save({...pending, sentAt:Date.now()});
        send("photo", {id:token, shortcut:token});
        show("Opening scan review…", true);
      }
    } catch {} finally { polling = false; }
  }
  function launch() {
    if (pending) {
      prepared = null;
      save(null);
    }
    if (!prepared || prepared.expires <= Date.now()) {
      show("Preparing TXP Scan. Tap the camera again.", true);
      prepare();
      return;
    }
    const ticket = prepared;
    prepared = null;
    try { sessionStorage.removeItem(preparedKey); } catch {}
    save(ticket);
    show("Return to Routes after scanning.", true);
    const url = new URL(ticket.submit, location.origin);
    location.href = "shortcuts://run-shortcut?name=TXP%20Scan&input=text&text=" + encodeURIComponent(url.href);
  }
  button.addEventListener("click", launch);
  document.addEventListener("visibilitychange", check);
  window.addEventListener("focus", check);
  const timer = setInterval(check, 1600);
  if (pending) {
    show(pending.sentAt ? "" : "Waiting for TXP Scan…", !pending.sentAt);
    check();
  } else prepare();
  return () => {
    alive = false;
    clearInterval(timer);
    button.removeEventListener("click", launch);
    document.removeEventListener("visibilitychange", check);
    window.removeEventListener("focus", check);
  };
}
