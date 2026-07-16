"""travel-search — keyless, multi-source flight & hotel price search.

Two query tools that price flights and hotels across several official MCP
endpoints, normalize the results (FX-stamped, price-basis-aware), and return a
ranked shortlist with booking deep-links. They are *query* tools, not booking
tools — the output is a shortlist to act on, never a purchase.

Public API:
    from travel_search.flights import search_flights
    from travel_search.hotels import search_hotels
"""

__version__ = "1.0.0"
