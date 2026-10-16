"""Test doubles for the vision-model seam.

``FakeVisionExtractor`` satisfies the same interface as
``lib.vision.ApiVisionExtractor`` (an ``extract(img, prompt) -> str``
method) but never touches the network — it returns canned strings the test
supplies. This is the second adapter that makes the seam real: prod uses
the real one, tests use this.
"""


class FakeVisionExtractor:
    """Return canned model text in order, one response per ``extract`` call.

    The image is ignored entirely — the point is that the test decides what
    "the model said." Pass a single string for the common one-photo case, or
    a list to drive several photos through one flow (a joint = BOX + PIN + RH
    photos), each with its own canned response.

    Records every ``(img, prompt)`` pair on ``.calls`` so a test can assert
    which prompt was sent.
    """

    def __init__(self, responses):
        if isinstance(responses, str):
            responses = [responses]
        self._responses = list(responses)
        self.calls = []

    def extract(self, img, prompt):
        self.calls.append((img, prompt))
        if not self._responses:
            raise AssertionError(
                "FakeVisionExtractor ran out of canned responses: extract() "
                "was called more times than responses were queued."
            )
        return self._responses.pop(0)
