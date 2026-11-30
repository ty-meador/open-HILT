"""Verdicts that must survive the change from 1.x to 2.0.0 callback dispatch."""

from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict
from hilt.lifecycle import State


class TestCallbackMigration:
    async def test_unconfirmed_fixture_cannot_pass_when_a_framework_argument_is_added(self) -> None:
        class Fixture(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("fixture ready", self._ready)

            # This is deliberately the 1.x signature. A second framework argument
            # would bind to the author's readiness flag and make the claim pass.
            async def _ready(self, utils: TestUtils, confirmed: bool = False) -> Verdict:
                if confirmed:
                    return PASS
                raise TestFailure("fixture readiness was never confirmed")

        result = await Fixture(name="station").run()
        assert result.state is State.FAIL
