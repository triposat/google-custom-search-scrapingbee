"""Set fixed keys before the adapter is imported."""
import os

# Fixed test values, so keys exported in your shell don't change the results.
os.environ["SCRAPINGBEE_API_KEY"] = "test-scrapingbee-key"
os.environ["ADAPTER_KEY"] = "test-adapter-key"
