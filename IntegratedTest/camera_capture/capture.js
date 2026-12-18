export default function mount({ parentElement, setTriggerValue }) {
  const unmountShortcut = mountShortcut(parentElement, setTriggerValue);
  const photo = parentElement.querySelector(".capture-input");
  const status = parentElement.querySelector(".capture-status");
  const control = parentElement.querySelector(".capture-control");
  let active = true;
  let timer = null;
  let previousFile = null;
  let busy = false;
  function show(message, processing = false) {
    status.textContent = message;
    status.hidden = !message;
    control.classList.toggle("is-processing", processing);
    control.setAttribute("aria-busy", String(processing));
  }
  show("");
function loadPhoto(url) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    const timeout = setTimeout(() => reject(new Error("photo decode timeout")), 15000);
    image.onload = () => { clearTimeout(timeout); resolve(image); };
    image.onerror = () => { clearTimeout(timeout); reject(new Error("photo decode failed")); };
    image.src = url;
  });
}
  async function capture() {
    const file = photo.files && photo.files[0];
    if (!active || busy || !file || file === previousFile) return;
    previousFile = file;
    busy = true;
    show("Preparing photo...", true);
    let url;
    try {
    url = URL.createObjectURL(file);
    const image = await loadPhoto(url);
    const width = image.naturalWidth;
    const height = image.naturalHeight;
    if (!width || !height) throw new Error("empty image");
    const scale = Math.min(1, 2000 / Math.max(width, height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    const ctx = canvas.getContext("2d", {alpha: false});
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
    let encoded = "";
    for (const quality of [0.86, 0.73, 0.60]) {
      const jpeg = canvas.toDataURL("image/jpeg", quality);
      if (!jpeg.startsWith("data:image/jpeg;base64,")) throw new Error("JPEG conversion failed");
      encoded = jpeg.slice("data:image/jpeg;base64,".length);
      if (encoded.length <= 1400000) break;
    }
    if (encoded.length > 3750000) throw new Error("photo too large");
      if (!active) return;
      show("Sending photo to Routes...", true);
      const id = Date.now() + ":" + Math.random();
      timer = setTimeout(() => {
        busy = false;
        show("No reply from Routes. Check the connection and try again.");
      }, 45000);
      setTriggerValue("photo", {id, image: encoded});
    } catch {
      if (!active) return;
      busy = false;
      show("Could not open this photo. Try a new photo or a JPEG.");
      setTriggerValue("photo", {id: Date.now() + ":" + Math.random(), error: true});
    } finally {
      if (active) photo.value = "";
      if (url) URL.revokeObjectURL(url);
    }
  }
  photo.addEventListener("change", capture);
  photo.addEventListener("input", capture);
  const resumed = () => { if (!document.hidden) capture(); };
  document.addEventListener("visibilitychange", resumed);
  return () => {
    unmountShortcut();
    active = false;
    clearTimeout(timer);
    photo.removeEventListener("change", capture);
    photo.removeEventListener("input", capture);
    document.removeEventListener("visibilitychange", resumed);
  };
}
