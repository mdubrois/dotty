"""An MCP server with two tools, used by ``examples/graphs/tools.json``.

The weather is invented, so no network is needed. Dotty starts this program itself.
"""

# third-party imports
from fastmcp import FastMCP

WEATHER = {"Lisbon": ("sunny", 24), "Oslo": ("snow", -3), "Paris": ("rain", 12)}

server = FastMCP("weather")


@server.tool
def list_cities() -> list[str]:
    """List the cities whose weather is known."""
    return sorted(WEATHER)


@server.tool
def get_weather(city: str) -> str:
    """Return the weather of a city.

    :param city: One of the names given by ``list_cities``.
    :raises ValueError: If the city is unknown.
    """
    if city not in WEATHER:
        raise ValueError(f"Unknown city {city!r}. Call list_cities first.")
    sky, degrees = WEATHER[city]
    return f"{city}: {sky}, {degrees} °C"


if __name__ == "__main__":
    server.run(show_banner=False)
