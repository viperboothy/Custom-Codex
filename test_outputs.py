"""Local previews, conversion boundaries and isolated interaction tests."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile
import os
import unittest

import output_data as data
import test_chat_tools


def archive(entries):
    buf = BytesIO()
    with ZipFile(buf, "w") as f:
        for name, xml in entries.items():
            f.writestr(name, xml)
    return buf.getvalue()


class Documents(unittest.TestCase):
    def test_sheet_sparse_cells_shared_text_and_cached_results(self):
        raw = archive({"xl/sharedStrings.xml": "<sst><si><t>Item</t></si></sst>",
                       "xl/worksheets/sheet1.xml":
                       '<sheet><row><c t="s" r="A1"><v>0</v></c><c r="C1"><v>Cost</v></c></row>'
                       '<row><c r="A2"><is><t>AAA</t></is></c><c r="C2"><f>4+1</f><v>5</v></c></row></sheet>',
                       "xl/worksheets/sheet2.xml": '<sheet><row><c r="B1"><v>33</v></c></row></sheet>'})
        output = data.prepare("sheet.xlsx",raw)
        self.assertEqual(output.kind,"sheet")
        self.assertEqual(output.pages[0][1], [["Item","","Cost"],["AAA","","5"]])
        self.assertEqual(output.pages[1][1], [["","33"]])
        self.assertNotIn("4+1",str(output.pages))
        self.assertEqual(data.series(output.pages[0][1]),[("Cost",[("AAA",5)])])

    def test_slide_order_untrusted_xml_and_documents(self):
        out = data.prepare("Slides.pptx",archive({
            "ppt/slides/slide10.xml":"<s><p><t>Ten</t></p></s>",
            "ppt/slides/slide2.xml":"<s><p><t>Two</t></p><p><t>body</t></p></s>"}))
        self.assertEqual(out.kind,"slides")
        self.assertEqual(out.pages[0][1],"Two\nbody")
        self.assertEqual(out.pages[1][1],"Ten")
        doc = data.prepare("Work.docx",archive({"word/document.xml":"<d><p><t>Plain</t></p></d>"}))
        self.assertEqual(doc.pages[0][1],"Plain")
        with self.assertRaises(ValueError):
            data.prepare("Work.docx",archive({"word/document.xml":'<!DOCTYPE r [<!ENTITY test "x">]><r>&test;</r>'}))

    def test_table_limit_and_export(self):
        out = data.message_output("\x60\x60\x60csv\nDay,Value\nMon,-2\nTue,10\nWed,Infinity\n\x60\x60\x60")
        self.assertEqual(data.series(out.pages[0][1]),[("Value",[("Mon",-2),("Tue",10)])])
        self.assertIn(b"'-x,-5,'=1+2",data.csv_export([["-x","-5","=1+2"]]))
        with self.assertRaises(ValueError):
            data.prepare("wide.csv", b","*256)
        with self.assertRaises(ValueError):
            data.message_output("x"*80001)
        with self.assertRaises(ValueError):
            data.read_output("https://example.invalid/file.csv")

    def test_snapshot_avoids_aliases_and_empty_files(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()/"preview.md"
            path.touch()
            with self.assertRaises(ValueError):
                data.read_output(path)
            path.write_bytes(b"# Title")
            out = data.read_output(path)
            path.write_bytes(b"changed")
            self.assertEqual(out.raw,b"# Title")
            link = path.with_name("test.md")
            try:
                link.symlink_to(path)
            except OSError:
                self.skipTest("No symlink permission")
            with self.assertRaises(ValueError):
                data.read_output(link)


@unittest.skipUnless(os.getenv("CC_TEST_QT") == "1","Private display required")
class Previews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_chat_tools.ChatTools.setUpClass()

    def setUp(self):
        t = self.t = test_chat_tools.ChatTools()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.fixture()
        t.win.resize(980,620)
        t.pump()
        from outputs_ui import pane
        self.p, self.out = t.page, pane(t.page)
        self.ws = t.ws
        self.addCleanup(self.out.close_pane)

    def present(self, text):
        from outputs_ui import preview_text
        preview_text(self.p,text)
        self.t.wait(lambda: bool(self.out.output))

    def test_side_by_side_markdown_save_local_copy_pdf_and_return(self):
        o = self.out
        self.present("# Summary\n\nPlain ![alt](file:///forbidden) <b>test</b>")
        self.assertIn("Summary",o.text.toPlainText())
        self.assertGreater(o.height(),310)
        self.assertGreater(self.p.log.width(),200)
        self.assertTrue(self.p.side.isHidden())
        self.assertTrue(self.p.prompt.isVisible())
        self.assertFalse(self.ws.settings.get("chatListHidden"))
        o.source.click()
        self.assertIn("# Summary",o.text.toPlainText())
        raw = o.export_data("pdf")
        self.assertIn("Summary",data.prepare("export.pdf",raw).pages[0][1])
        with TemporaryDirectory() as tmp:
            target = Path(tmp).resolve()/"Output.md"
            with patch("outputs_ui.QFileDialog.getSaveFileName",return_value=(str(target),"")):
                o.export_as("copy")
            self.assertEqual(target.read_bytes(),o.output.raw)
        o.close_pane()
        self.t.pump()
        self.assertFalse(self.p.side.isHidden())
        self.assertFalse(self.ws.active)

    def test_sheet_chart_image_svg_limits_and_line_export(self):
        self.present("\x60\x60\x60csv\nName,Reading\nA,-15\nB,3\n\x60\x60\x60")
        o = self.out
        self.assertEqual(o.model.columnCount(),2)
        self.assertEqual(o.model.rowCount(),3)
        self.assertIn(b"B,3",o.export_data("csv"))
        o.chart.select(0)
        self.assertEqual(o.stack.currentWidget(),o.image)
        png = o.export_data("png")
        self.assertEqual(data.prepare("chart.png",png).kind,"image")
        o.plus.click()
        self.assertGreater(o.image.factor,1)
        self.present('<svg width="80" height="55"><rect width="55" height="33" fill="blue"/></svg>')
        self.assertEqual(o.image.image.pixelColor(12,12).name(),"#0000ff")
        for body in ('<image href="file:///tmp/no.png"/>', '<script>alert(1)</script>',
                     '<use href="#x"/>','<path style="fill:url(https://example.invalid/a)"/>'):
            with self.assertRaises(ValueError):
                data.message_output("<svg>"+body+"</svg>")

    def test_close_drops_late_results_and_profile_switch_clears_preview(self):
        self.present("First output")
        o = self.out
        ticket, output = o.pending, o.output
        o.close_pane()
        o.ready(ticket,output)
        self.assertIsNone(o.output)
        self.present("Another output")
        self.ws.chat.reset(self.t.folder,"second","Different chat","a")
        self.t.home.refresh()
        self.t.pump()
        self.assertIsNone(o.output)
        self.assertTrue(o.isHidden())

    def test_sheet_without_numbers_does_not_offer_an_unavailable_chart(self):
        self.present("```csv\nproduct,colour\napple,red\n```")
        self.assertTrue(self.out.chart.isHidden())
        self.assertIn("no numeric data", self.out.info.text())
        self.assertTrue(self.out.grid.isVisible())

    def test_html_requires_explicit_decision_and_has_no_network_preview_mode(self):
        from prototype_ui import asset_directory
        self.present("<html><body>Read me</body></html>")
        o = self.out
        self.assertIsNone(o.live.renderer)
        self.assertIsNone(asset_directory(self.p, o.output))
        with patch("outputs_ui.message",return_value=False):
            o.interactive.click()
        self.assertFalse(self.ws.previews)
        self.assertIsNone(o.live.renderer)
        self.assertIn("Read me",o.text.toPlainText())
        path = Path(self.t.folder)/"index.html"
        path.write_bytes(o.output.raw)
        self.assertEqual(asset_directory(self.p,data.read_output(path)),path.parent)

    @unittest.skipUnless(os.getenv("CC_TEST_BROWSER")=="1","Isolated Qt WebEngine fixture required")
    def test_live_local_preview_in_chat_receives_click_and_stops_on_request(self):
        self.present('<html><body style="background-color:red" onclick="document.body.style.backgroundColor='
                     "'lime'" + '"><div style="height:400px">Click</div></body></html>')
        o = self.out
        with patch("outputs_ui.message", return_value=True):
            o.interactive.click()
        renderer = o.live.renderer
        self.assertIn(renderer, self.ws.previews)
        def background(color):
            return not o.live.image.isNull() and o.live.image.pixelColor(52,125).name()==color
        self.t.wait(lambda:background("#ff0000"))
        o.live.send("click")
        self.t.wait(lambda:background("#00ff00"))
        self.assertTrue(o.export_data("png").startswith(b"\x89PNG"))
        self.ws.close_previews()
        self.t.wait(lambda: o.live.renderer is None)
        self.assertFalse(self.ws.previews)
        self.assertEqual(o.stack.currentWidget(),o.text)
