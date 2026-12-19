__version__ = "0.0.1"

# Keep placeholder resident addresses (@residents.invalid) out of the Email
# Queue in every process (web, workers, scheduler, console). See email_filter.py.
try:
	from estate_ops.email_filter import install as _install_email_filter

	_install_email_filter()
except Exception:  # never let this break importing the app (e.g. during pip/build)
	pass

# Every failed password sign-in shows the same message (portal/signin.py).
try:
	from estate_ops.portal.signin import install as _install_signin_message

	_install_signin_message()
except Exception:
	pass

# Administrator and the Master user never sign in with a password over HTTP (master.py, spec section 10).
try:
	from estate_ops.master import install_login_guard as _install_login_guard

	_install_login_guard()
except Exception:
	pass
