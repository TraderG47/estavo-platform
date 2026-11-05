__version__ = "0.0.1"

# Keep placeholder resident addresses (@residents.invalid) out of the Email
# Queue in every process (web, workers, scheduler, console). See email_filter.py.
try:
	from estate_ops.email_filter import install as _install_email_filter

	_install_email_filter()
except Exception:  # never let this break importing the app (e.g. during pip/build)
	pass
