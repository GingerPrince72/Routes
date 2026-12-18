export default function mount({ parentElement, setTriggerValue }) {
  const button = parentElement.querySelector(".location-button");
  const label = parentElement.querySelector(".location-status");
  let active = true;
  let pending = false;
  const finish = (result) => {
    if (!active || !pending) return;
    pending = false;
    button.disabled = false;
    label.textContent = "";
    setTriggerValue("location", result);
  };
  const error = (code) => finish({status: "error", code});

  button.onclick = () => {
    if (pending) return;
    pending = true;
    button.disabled = true;
    label.textContent = "Finding your location…";
    if (!window.isSecureContext) return error("insecure");
    if (!navigator.geolocation) return error("unsupported");
    try {
      navigator.geolocation.getCurrentPosition(
        ({coords, timestamp}) => finish({
          status: "success",
          latitude: coords.latitude,
          longitude: coords.longitude,
          accuracy: coords.accuracy,
          timestamp,
        }),
        ({code}) => error(({1: "denied", 2: "unavailable", 3: "timeout"})[code] || "unavailable"),
        {enableHighAccuracy: true, maximumAge: 0, timeout: 12_000},
      );
    } catch (exception) {
      error(exception && exception.name === "SecurityError" ? "denied" : "unavailable");
    }
  };

  return () => {
    active = false;
    button.onclick = null;
    button.disabled = false;
    label.textContent = "";
  };
}
