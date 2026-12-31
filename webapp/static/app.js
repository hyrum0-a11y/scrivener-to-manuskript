// Makes the site an installable app: registers the service worker, shows the
// Install button when the browser offers it, and remembers the last conversion
// on this device so that closing the app doesn't lose it.
(function () {
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

  const $ = (id) => document.getElementById(id);
  const installed = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

  // --- Install card (home page) ---
  const card = $("install");
  if (card && !installed) {
    let offer = null;
    addEventListener("beforeinstallprompt", (e) => {
      e.preventDefault();
      offer = e;
      card.hidden = false;
      $("install-button").hidden = false;
    });
    addEventListener("appinstalled", () => { card.hidden = true; });
    $("install-button").addEventListener("click", async () => {
      if (!offer) return;
      offer.prompt();
      await offer.userChoice;
      offer = null;  // an offer works once; the browser sends a new one if it may
      card.hidden = true;
    });
    // iPhones and iPads never send an offer: say how to do it by hand.
    if (/iPhone|iPad|iPod/.test(navigator.userAgent) ||
        (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)) {
      card.hidden = false;
      $("install-ios").hidden = false;
    }
  }

  // --- Last conversion ---
  const KEY = "authortools-last-job";
  const store = {
    get() { try { return JSON.parse(localStorage.getItem(KEY)); } catch (e) { return null; } },
    set(v) { try { localStorage.setItem(KEY, JSON.stringify(v)); } catch (e) { /* private mode */ } },
    clear() { try { localStorage.removeItem(KEY); } catch (e) { /* private mode */ } },
  };
  const job = $("job");
  if (job) store.set({ url: location.pathname });

  const resume = $("resume");
  const last = resume && store.get();
  if (last && /^\/jobs\/[\w-]+$/.test(last.url)) {
    fetch(last.url, { cache: "no-store" }).then((res) => {
      if (res.ok) {
        $("resume-link").href = last.url;
        resume.hidden = false;
      } else if (res.status === 404) {
        store.clear();  // deleted from the server
      }
    }).catch(() => {});
  }

  // --- Offline page: it stands in for the page that couldn't load ---
  if ($("retry")) {
    const again = () => location.reload();
    $("retry").addEventListener("click", again);
    addEventListener("online", again);
    setInterval(() => {
      fetch("/healthz", { cache: "no-store" }).then((r) => { if (r.ok) again(); }).catch(() => {});
    }, 5000);
  }
})();
