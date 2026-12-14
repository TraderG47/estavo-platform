/* The /gate camera scanner: the browser's BarcodeDetector where there is one, else the bundled jsQR.
 * EstavoScan(onText, onUnavailable): opens the back camera full-screen; onText(text) returns true to close. */
(function () {
	const FALLBACK = "/assets/estate_ops/js/vendor/jsQR.js";

	function loadFallback() {
		if (window.jsQR) return Promise.resolve();
		return new Promise((resolve, reject) => {
			const s = document.createElement("script");
			s.src = FALLBACK; s.onload = resolve; s.onerror = reject;
			document.head.appendChild(s);
		});
	}

	async function reader() {
		if ("BarcodeDetector" in window) {
			try {
				const detector = new window.BarcodeDetector({ formats: ["qr_code"] });
				return async (video) => { const found = await detector.detect(video); return found.length ? found[0].rawValue : null; };
			} catch (e) { /* fall through to the bundled reader */ }
		}
		await loadFallback();
		const canvas = document.createElement("canvas"), context = canvas.getContext("2d", { willReadFrequently: true });
		return async (video) => {
			const width = Math.min(video.videoWidth, 800), height = Math.round(video.videoHeight * width / video.videoWidth);
			if (!width || !height) return null;
			canvas.width = width; canvas.height = height;
			context.drawImage(video, 0, 0, width, height);
			const found = window.jsQR(context.getImageData(0, 0, width, height).data, width, height);
			return found ? found.data : null;
		};
	}

	function overlay() {
		const box = document.createElement("div");
		box.id = "scanner";
		box.style.cssText = "position:fixed;inset:0;background:#000;z-index:2000;display:flex;flex-direction:column";
		box.innerHTML = '<video playsinline muted style="flex:1;min-height:0;width:100%;object-fit:cover"></video>' +
			'<p id="scan-note" style="color:#fff;text-align:center;margin:6px">Point the camera at the QR code</p>' +
			'<div style="display:flex;gap:8px;padding:8px"><button type="button" id="torch" hidden style="flex:1;padding:16px;font-size:1.1rem">Torch</button>' +
			'<button type="button" id="scan-close" style="flex:1;padding:16px;font-size:1.1rem">Close</button></div>';
		document.body.appendChild(box);
		return box;
	}

	window.EstavoScan = async function (onText, onUnavailable) {
		let stream;
		try {
			stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
		} catch (e) {
			onUnavailable();
			return;
		}
		const box = overlay(), video = box.querySelector("video"), note = box.querySelector("#scan-note");
		let open = true;
		const close = () => { open = false; stream.getTracks().forEach((t) => t.stop()); box.remove(); };
		box.querySelector("#scan-close").onclick = close;
		const track = stream.getVideoTracks()[0], torch = box.querySelector("#torch");
		if (track.getCapabilities && track.getCapabilities().torch) {
			let on = false;
			torch.hidden = false;
			torch.onclick = () => { on = !on; track.applyConstraints({ advanced: [{ torch: on }] }).catch(() => {}); };
		}
		video.srcObject = stream;
		let read;
		try { await video.play(); read = await reader(); }
		catch (e) { close(); onUnavailable(); return; }
		let last = "";
		(async function look() {
			if (!open) return;
			let text = null;
			try { text = await read(video); } catch (e) {}
			if (open && text && text !== last) {
				last = text;
				const answer = onText(text);
				if (answer === true) { close(); return; }
				if (typeof answer === "string") note.textContent = answer;
			}
			setTimeout(look, 150);
		})();
	};
})();
