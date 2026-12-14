import unittest
from unittest.mock import patch

import finance_agent_mcp as agent
import finance_runtime as runtime

from ordivon_capital.trading.usdm_protocol import Intent


class DiagnosticsTest(unittest.TestCase):
    def test_native_fills_belong_to_verified_holdout_only(self):
        from finance_equity_perp_mcp import PerpetualPaperReadback
        from finance_lab_mcp import observed_fills

        row = PerpetualPaperReadback(
            symbol="QQQUSDT", status="VERIFIED", fills=4, fill_times_ms=[1, 10, 19, 20]
        )
        self.assertEqual(observed_fills(row, 10, 20), 2)
        self.assertEqual(observed_fills(row, 21, 30), 0)
        row.status = "UNKNOWN"
        self.assertEqual(observed_fills(row, 10, 20), 0)
        self.assertNotIn("fill_times_ms", row.model_dump())

    def test_no_margin_does_not_disable_reduction(self):
        session = agent.UsdmRecovery(
            phase="READY",
            ownerPresent=True,
            positions={"QQQUSDT:SHORT": "0.01"},
            availableWithinBudgetUSDT="0",
            resume="OBSERVE_OWNER",
        )

        def reasons(leg, qty):
            return runtime.constraints(
                Intent("QQQUSDT", "diagnostic", "BUY", leg, qty, "600"), session, "605"
            )

        self.assertEqual(reasons("SHORT", "0.01"), [])
        self.assertEqual(reasons("SHORT", "0.02"), ["REDUCTION_EXCEEDS_LEG"])
        self.assertIn("FLATTEN_OPPOSITE_LEG_FIRST", reasons("LONG", "0.02"))
        session.positions = {}
        session.availableWithinBudgetUSDT = "12"
        self.assertEqual(reasons("LONG", "0.02"), ["INSUFFICIENT_AVAILABLE_BUDGET"])
        session.ownerPresent = False
        self.assertEqual(reasons("LONG", "0.02"), ["SESSION_RECONCILIATION_REQUIRED"])

    def test_unavailable_paper_never_assumes_no_position(self):
        journal = runtime.PerpetualPaperReadback(symbol="SPYUSDT", status="UNKNOWN")
        with (
            patch.object(runtime, "paper", return_value=journal),
            patch.object(runtime, "active_revision", return_value=None),
        ):
            state = runtime.inspect_paper("SPYUSDT", None, None)
        self.assertIn("VERIFY_PG_JOURNAL", state.blockers)
        self.assertIsNone(state.realizedPlusFundingLessFeesMinor)

    def test_missing_pg_status_is_explicit(self):
        for env in ({}, {"ORDIVON_CAPITAL_USDM_PG_DSN": " \t"}):
            with (
                self.subTest(env=env),
                patch.dict(agent.os.environ, env, clear=True),
                patch.object(agent.subprocess, "check_output") as read,
            ):
                read.return_value = b'{"phase":"EMPTY"}'
                view = agent.finance_usdm_recovery()
                self.assertEqual((view.phase, view.resume), ("UNCONFIGURED", "CONFIGURE_PG"))
                read.assert_not_called()

    def test_nonzero_status_never_promotes_stdout_to_ready(self):
        with (
            patch.dict(agent.os.environ, {"ORDIVON_CAPITAL_USDM_PG_DSN": "fixture"}, clear=True),
            patch.object(agent.subprocess, "check_output") as read,
        ):
            read.side_effect = agent.subprocess.CalledProcessError(
                3, "status", output=b'{"phase":"READY","ownerPresent":true}'
            )
            view = agent.finance_usdm_recovery()
            self.assertEqual((view.phase, view.resume), ("UNAVAILABLE", "CHECK_PG"))
            self.assertFalse(view.ownerPresent)

    def test_paper_service_reads_require_loaded_and_successful_systemd_observations(self):
        from subprocess import CompletedProcess

        def observe(cmd, **kwargs):
            if cmd[0] == "/usr/bin/bash":
                return CompletedProcess(
                    cmd,
                    0,
                    b'{"stream":"finance-eth-spot-hourly-v1","status":"VERIFIED",'
                    b'"nextAction":"REPLAY_THEN_REFRESH_POLICY"}',
                )
            self.assertEqual(cmd[0], "systemctl")
            unit = cmd[2]
            seen.append(unit)
            self.assertEqual(cmd[1], "show")
            return CompletedProcess(
                cmd, code, f"Id={unit}\nLoadState={load}\nActiveState={state}\n"
            )

        with (
            patch.dict(agent.os.environ, {}, clear=True),
            patch.object(agent.Path, "is_file", return_value=True),
            patch.object(agent.subprocess, "run", side_effect=observe),
        ):
            for code, load, state, expected in (
                (0, "loaded", "active", True),
                (0, "loaded", "inactive", False),
                (0, "loaded", "failed", False),
                (1, "loaded", "active", None),
                (0, "loaded", "unknown", None),
                (0, "not-found", "inactive", None),
            ):
                with self.subTest(code=code, load=load, state=state):
                    seen = []
                    spot = agent.finance_paper_recovery()
                    equity = agent.finance_equity_perp_paper_recovery("QQQUSDT")
                    self.assertEqual(
                        seen,
                        [
                            "ordivon-capital-paper.service",
                            "ordivon-capital-equity-perp-paper@QQQUSDT.service",
                        ],
                    )
                    self.assertEqual((spot.status, equity.status), ("VERIFIED", "VERIFIED"))
                    self.assertEqual(
                        (spot.deployedServiceActive, equity.service_active), (expected, expected)
                    )

                    result = agent.unit_status(seen[0])
                    self.assertEqual(result.exit_code, code)
                    self.assertEqual(result.active, None if code else state)
                    self.assertEqual(result.load, None if code else load)

    def test_unbound_or_ambiguous_service_output_cannot_prove_activity(self):
        with patch.object(agent.subprocess, "run") as run:
            run.return_value.returncode = 0
            for row in ("Id=other.service", "Id=a.service\nActiveState=failed"):
                with self.subTest(row=row):
                    run.return_value.stdout = f"{row}\nLoadState=loaded\nActiveState=active\n"
                    self.assertIsNone(agent.unit_status("a.service").is_active)
