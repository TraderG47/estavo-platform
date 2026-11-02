// Minimal service worker — just enough for "Add to Home Screen" installability.
// No offline caching yet; every request still goes to the network.
self.addEventListener("install", (event) => {
	self.skipWaiting();
});

self.addEventListener("fetch", () => {
	// Intentionally a no-op passthrough — a fetch listener existing at all
	// is what makes browsers treat this as an installable PWA.
});
