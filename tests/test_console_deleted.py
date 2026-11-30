"""Запізнілий рядок від потоку (reconnect failed) після закриття вкладки не має кидати RuntimeError."""
from PyQt6 import sip
from PyQt6.QtWidgets import QTextEdit


def test_console_ignores_deleted_edit(qapp):
    from ssh.ansi_console import AnsiConsole
    edit = QTextEdit()
    con = AnsiConsole(edit)
    con.write_system_line("ok")
    sip.delete(edit)
    con.write_system_line("[RECONNECT] late")
    con.feed("late output\n")
    con.clear()
    assert not con.alive()
