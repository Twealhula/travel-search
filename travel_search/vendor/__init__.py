# Marks travel_search/vendor as a package so the vendored google_hotels tree
# ships in the built wheel. At runtime google_hotels is imported top-level via
# the sys.path shim in hotels.py, not as travel_search.vendor.google_hotels.
