"""
A fake paginated API for Question 3. No network, no live system.

It holds `total` records and returns them `page_size` at a time.
`timeouts` says which page requests should fail, e.g. {2: 1} means
"the first request for page 2 times out; later requests for page 2 work".
"""

import math


class ApiTimeout(Exception):
    """Stands in for a network timeout."""


class MockPaginatedAPI:
    def __init__(self, total=800, page_size=500, timeouts=None):
        self.page_size = page_size
        self.records = [
            {"source_id": f"REC-{i:04d}", "facility_id": f"{1000 + i % 37:04d}", "services": i % 9}
            for i in range(1, total + 1)
        ]
        self.total_pages = math.ceil(total / page_size)
        self.timeouts = dict(timeouts or {})   # page -> how many more times to fail
        self.calls = []                        # every request, for evidence

    def get_page(self, page):
        if self.timeouts.get(page, 0) > 0:
            self.timeouts[page] -= 1
            self.calls.append((page, "TIMEOUT"))
            raise ApiTimeout(f"request for page {page} timed out")
        start = (page - 1) * self.page_size
        chunk = self.records[start:start + self.page_size]
        self.calls.append((page, f"OK {len(chunk)} records"))
        return {
            "page": page,
            "total_pages": self.total_pages,
            "total_records": len(self.records),
            "records": chunk,
        }
