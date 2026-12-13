"""Klientų laiškai kode (email-as-code): katalogas, vertimai, bendras maketas."""
from .catalog import EMAILS, EmailSpec
from .i18n import EMAIL_LANGUAGES, resolve_language
from .render import RenderedEmail, render_email, render_sample

__all__ = ["EMAILS", "EMAIL_LANGUAGES", "EmailSpec", "RenderedEmail",
           "render_email", "render_sample", "resolve_language"]
