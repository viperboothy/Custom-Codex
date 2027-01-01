"""The native providers are exercised with disposable catalogues. Never update host software."""
import json
import os
from dataclasses import replace
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import software_updates as su


class Provider(unittest.TestCase):
    def manager(self,name):
        m=su.Manager()
        m.name,m.path=name,Path("sample-manager")
        return m

    def test_linux_match_location_origin_ref_and_commit(self):
        m=self.manager(su.FLATPAK)
        before="org.sample.Player/x86_64/stable\tremote\tPlayer\t1.1\t"+"a"*12+"\n"
        after="app/org.sample.Player/x86_64/stable\tremote\tPlayer\t1.2\t"+"b"*12+"\n"
        calls=[]
        def run(args,applying=False):
            calls.append((args,applying))
            if "--system" in args:
                return ""
            if args[0]=="list":
                return before
            if args[0]=="remote-ls":
                return after+after.replace("\tremote","\telsewhere")
            raise AssertionError("Unexpected invocation")
        with patch.object(m,"run",run):
            report=m.scan()
        self.assertFalse(report.warnings)
        self.assertEqual(len(report.packages),1)
        p=report.packages[0]
        self.assertIn("1.1",p.details)
        self.assertIn("b"*12,p.details)
        self.assertEqual((p.scope,p.origin),("user","remote"))
        self.assertFalse(any(x[1] for x in calls))
        installed=after[4:]
        with patch.object(m,"run",side_effect=[before,after,"","b"*64,"",installed,"","",installed]) as proc:
            self.assertFalse(m.upgrade(p).packages)
        actions=[c.args[0] for c in proc.call_args_list if c.kwargs.get("applying")]
        self.assertEqual(actions,[["update","--user","--app","--noninteractive","--no-related",
                                   "--commit="+"b"*64,"app/org.sample.Player/x86_64/stable"]])

    def test_linux_same_version_different_revision_requires_recheck(self):
        m=self.manager(su.FLATPAK)
        old="org.sample.Player/x86_64/stable\tremote\tPlayer\t1\t"+"a"*12
        new=old[:-12]+"b"*12
        with patch.object(m,"run",side_effect=[old,new,""]):
            p,=m.scan().packages
        with patch.object(m,"run",side_effect=[old,new,"","c"*64]) as invoke:
            with self.assertRaisesRegex(ValueError,"different build"):
                m.upgrade(p)
            self.assertFalse(any(c.kwargs.get("applying") for c in invoke.call_args_list))

    def test_incomplete_flatpak_scan_preserves_other_scope(self):
        m=self.manager(su.FLATPAK)
        local="org.test.App/aarch64/edge\tsample\tVideo app\t\t"+"1"*12
        with patch.object(m,"run",side_effect=[ValueError("Unavailable"),local,local[:-12]+"2"*12]):
            r=m.scan()
        self.assertEqual(r.packages[0].scope,"system")
        self.assertTrue(r.warnings)
        with self.assertRaises(ValueError):
            su.flat_rows("unreadable row")
        with self.assertRaises(ValueError):
            su.flat_rows(local.replace("org.test.App","--all"))

    def test_homebrew_taps_formulae_casks_and_pins(self):
        m=self.manager(su.BREW)
        formula=dict(name="tools/tap/sample@3",installed_versions=["1","2"],current_version="3.1")
        cask=dict(name="media-player",installed_versions=["1.0"],current_version="1.1")
        data=json.dumps(dict(formulae=[formula,{**formula,"pinned":True}],casks=[cask]))
        with patch.object(m,"run",return_value=data) as runner:
            f,c=m.scan().packages
            runner.assert_called_once_with(["outdated","--json=v2"])
        self.assertEqual(m.command(f),["upgrade","--formula","tools/tap/sample@3"])
        self.assertEqual(m.command(c),["upgrade","--cask","media-player"])
        self.assertEqual(f.installed,"1, 2")
        for bad in ("-v","--all","test/../../demo","test; echo","bad app"):
            with self.assertRaises(ValueError):
                m.command(replace(c,identity=bad))
        for invalid in ("{}","bad","null",'{"formulae":[1],"casks":[]}'):
            with self.assertRaises(ValueError):
                su.brew_rows(invalid)

    def test_winget_table_exact_version_and_no_default_approval(self):
        m=self.manager(su.WINGET)
        data=("Progress\r\nName  Id   Version  Available  Source\n"+"-"*62+
              "\nVideo Player   Tools.Video 1.12 1.21 winget\n"
              "Editor   Example.Editor 2.0.0 2.0.3\n"
              "Clipped name  Other.Sh… 2 3 winget\n"
              "Unknown app  Brand.Editor Unknown 5 winget\n3 upgrades available.\n")
        with patch.object(m,"run",return_value=data) as proc:
            r=m.scan()
            proc.assert_called_once_with(["upgrade","--source","winget","--disable-interactivity"])
        self.assertEqual(len(r.packages),2)
        self.assertTrue(r.warnings)
        p=r.packages[0]
        self.assertEqual(m.command(p),["upgrade","--source","winget","--id","Tools.Video","--exact",
                                      "--version","1.21","--disable-interactivity"])
        self.assertEqual(r.packages[1].name,"Editor")
        self.assertFalse(su.winget_rows("No available upgrade found.").packages)
        with self.assertRaises(ValueError):
            su.winget_rows("Accept terms to continue")

    def test_version_change_duplicate_and_failure_cannot_upgrade(self):
        m=self.manager(su.BREW)
        p=su.Package(su.BREW,"formula","sample","sample","1","2")
        for rows in ((), (p,p), (replace(p,candidate="3"),), (replace(p,scope="cask"),)):
            with patch.object(m,"scan",return_value=su.Report(rows)),patch.object(m,"run") as invoke:
                with self.assertRaises(ValueError):
                    m.upgrade(p)
                invoke.assert_not_called()
        with patch.object(m,"scan",return_value=su.Report((p,))),patch.object(m,"run") as invoke:
            with self.assertRaisesRegex(ValueError,"still listed"):
                m.upgrade(p)
            invoke.assert_called_once_with(["upgrade","--formula","sample"],applying=True)
        with patch.object(m,"scan",side_effect=[su.Report((p,)),su.Report(())]),patch.object(m,"run"):
            self.assertEqual(m.upgrade(p).packages,())

    def test_runner_uses_argv_and_minimal_environment(self):
        m=self.manager(su.WINGET)
        with patch.dict(os.environ,{"CUSTOM_CODEX_API_KEY":"fixture","OPENAI_API_KEY":"fixture","GITHUB_TOKEN":"fixture"}):
            with patch("software_updates.subprocess.run",return_value=subprocess.CompletedProcess([],0,b"ok")) as run:
                self.assertEqual(m.run(["upgrade"]),"ok")
            self.assertFalse(run.call_args.kwargs["shell"])
            for key in ("CUSTOM_CODEX_API_KEY","OPENAI_API_KEY","GITHUB_TOKEN"):
                self.assertNotIn(key,run.call_args.kwargs["env"])
        with patch("software_updates.subprocess.run",side_effect=subprocess.TimeoutExpired("manager",1)):
            with self.assertRaisesRegex(ValueError,"timed out"):
                m.run(["list"])
        with patch("software_updates.subprocess.run",return_value=subprocess.CompletedProcess([],1,b"private text")):
            with self.assertRaisesRegex(ValueError,"code 1") as exc:
                m.run(["list"])
            self.assertNotIn("private text",str(exc.exception))


if __name__=="__main__":
    unittest.main()
