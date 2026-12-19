"""Compatibility no-op for the retired generic RAKURS route registry.

All HTTP domains are registered by dedicated Blueprints. The module remains
importable because older deploy scripts still include it in their manifests.
"""
DOMAIN_ROUTES = {}


def register(app):
    return None
