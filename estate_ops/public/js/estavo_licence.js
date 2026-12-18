// The ESTAVO licence banner in desk (spec 9.2): demo, warnings from E-30, cut-off and grace. Platform text, not a setting.
(function () {
	function show() {
		const lic = frappe.boot && frappe.boot.estavo_licence;
		if (!lic || !lic.banner || document.getElementById("estavo-licence-banner")) return;
		const bar = document.createElement("div");
		bar.id = "estavo-licence-banner";
		bar.setAttribute("role", "status");
		bar.style.cssText = "padding:6px 16px;font-size:13px;text-align:center;color:#1f2937;background:" +
			(lic.status === "grace" || lic.status === "cutoff" ? "#fde68a" : lic.demo && lic.status === "active" ? "#dbeafe" : "#fef3c7");
		bar.textContent = lic.banner;
		if (lic.can_view) {
			const a = document.createElement("a");
			a.href = "/app/subscription";
			a.textContent = " " + __("Subscription");
			a.style.marginLeft = "8px";
			bar.appendChild(a);
		}
		document.body.insertBefore(bar, document.body.firstChild);
	}
	if (window.frappe && frappe.boot) { $(document).ready(show); }
})();
