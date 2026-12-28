import unittest
from unittest.mock import patch, Mock
from linux_input import Shortcut,get_shortcuts,type_text,replace_native,NativeField
from settings import Settings
from context import Snapshot,insertion_target
from clipboard import Clipboard

class LinuxTests(unittest.TestCase):
    def test_shortcuts(self):
        self.assertEqual(Shortcut.parse("Ctrl+Alt+Space"),Shortcut(3,32))
        self.assertTrue(Shortcut.parse("Right Ctrl").matches({0xA3}))
        self.assertFalse(Shortcut.parse("Right Ctrl").matches({0xA2}))
        self.assertFalse(Shortcut.parse("Right Ctrl").matches({0xA3,65}))
        with self.assertRaises(ValueError): get_shortcuts(Settings(hold="Ctrl+Alt+V"))
    @patch("linux_input.focused_target",return_value=(3,4))
    @patch("linux_input.command")
    def test_changed_focus_blocks_typing(self,cmd,_focus):
        self.assertFalse(type_text("example",(1,2))); cmd.assert_not_called()
    @patch("linux_input.native_field")
    def test_changed_native_field_blocks_replacement(self,field):
        original=NativeField("fixture",0,(0,1),"before")
        field.return_value=(NativeField("fixture",0,(1,2),"after"),"ABC")
        self.assertFalse(replace_native((1,2),original,"x"))
    @patch("context.focused_target",return_value=(1,2))
    @patch("context.capture",return_value=Snapshot((1,2),(1,), "changed"))
    def test_changed_selection_blocks_edit(self,_capture,_focus):
        self.assertIsNone(insertion_target(Snapshot((1,2),(1,),"original"),True,False))
    @patch("clipboard.contents",return_value=b"new user copy")
    @patch("clipboard.write")
    def test_new_clipboard_copy_wins(self,write,_contents):
        clipboard=Clipboard(Mock()); clipboard.pending=(b"old",b"temporary")
        clipboard.restore();write.assert_not_called()
    @patch("clipboard.types",return_value=b"image/png\nUTF8_STRING")
    @patch("clipboard.write")
    def test_non_text_clipboard_not_overwritten(self,write,_types):
        self.assertFalse(Clipboard(Mock()).stage("synthetic",True)); write.assert_not_called()

if __name__=="__main__": unittest.main()
