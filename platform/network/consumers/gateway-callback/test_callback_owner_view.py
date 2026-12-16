import os
import socket
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import resolver_capability as rc


@unittest.skipUnless(os.geteuid() == 0, "native root-owned AF_UNIX fixture; run with the owner")
class NativeOwnerView(unittest.TestCase):
    def test_stable_view_rejects_old_epoch_without_overwriting_stamp(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            view = root / "view"
            view.mkdir(mode=0o711)
            with patch.object(rc, "ROOT", root):
                self.assertEqual(rc.owned_view(), view)
                def new_pair():
                    for name in ("connect.sock", "resolve.sock"):
                        path = view / name
                        path.unlink(missing_ok=True)
                        with socket.socket(socket.AF_UNIX) as carrier:
                            carrier.bind(str(path))
                    return tuple(rc.checked_path(view / name, True) for name in ("connect.sock", "resolve.sock"))
                first = rc.OwnerEpoch("1" * 64, *new_pair(), 0)
                self.assertEqual(rc.owner_sockets(publishing=True), (first.transport, first.resolver))
                path = view / rc.GENERATION_FILE
                rc.commission(path, first, staging=root)
                before = rc.load_generation(path)
                self.assertEqual(rc.owner_sockets(), (first.transport, first.resolver))
                self.assertEqual(set(x.name for x in view.iterdir()),
                                 {"connect.sock", "resolve.sock", "generation.json"})
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o444)
                second = rc.OwnerEpoch("2" * 64, *new_pair(), 0)
                with self.assertRaisesRegex(rc.Refused, "OwnerGenerationChanged"):
                    rc.verified_epoch(second, before[1])
                with self.assertRaises(FileExistsError):
                    rc.commission(path, second, staging=root)
                self.assertEqual(rc.load_generation(path), before)
                self.assertEqual(set(x.name for x in root.iterdir()), {"view"})

    def test_active_exact_three_and_publish_exact_pair(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            view = root / "view"
            view.mkdir(mode=0o711)
            with patch.object(rc, "ROOT", root), socket.socket(socket.AF_UNIX) as a, socket.socket(socket.AF_UNIX) as b:
                for sock, name in ((a, "connect.sock"), (b, "resolve.sock")):
                    with self.assertRaisesRegex(rc.Refused, "CallbackViewUnavailable"):
                        rc.owner_sockets()
                    with self.assertRaisesRegex(rc.Refused, "CallbackViewUnavailable"):
                        rc.owner_sockets(publishing=True)
                    sock.bind(str(view / name))
                with self.assertRaisesRegex(rc.Refused, "CallbackViewUnavailable"):
                    rc.owner_sockets()
                first = rc.OwnerEpoch("1" * 64, *rc.owner_sockets(publishing=True), 0)
                extra = view / "foreign"
                extra.touch()
                with self.assertRaisesRegex(rc.Refused, "CallbackViewUnavailable"):
                    rc.owner_sockets(publishing=True)
                extra.unlink()
                rc.commission(view / rc.GENERATION_FILE, first, staging=root)
                rc.owner_sockets()
                with self.assertRaisesRegex(rc.Refused, "CallbackViewUnavailable"):
                    rc.owner_sockets(publishing=True)
                extra.touch()
                with self.assertRaisesRegex(rc.Refused, "CallbackViewUnavailable"):
                    rc.owner_sockets()
                self.assertTrue(extra.is_file())
                self.assertTrue((view / rc.GENERATION_FILE).is_file())

    def test_writable_or_linked_view_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            view = root / "view"
            view.mkdir(mode=0o711)
            with patch.object(rc, "ROOT", root):
                view.chmod(0o733)
                with self.assertRaisesRegex(rc.Refused, "UnsafeSocketIdentity"):
                    rc.owned_view()
                view.rmdir()
                target = root / "foreign"
                target.mkdir(mode=0o711)
                view.symlink_to(target, target_is_directory=True)
                with self.assertRaisesRegex(rc.Refused, "UnsafeSocketIdentity"):
                    rc.owned_view()
