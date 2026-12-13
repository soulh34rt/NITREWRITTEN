import ast
from pathlib import Path

from nwnmods import config
from nwnmods.texts import TEXTS, normalize_language, translate


def test_translation_tables_have_identical_keys_and_english_is_default():
    assert set(TEXTS["en"]) == set(TEXTS["es"])
    assert normalize_language("en") == "en"
    assert normalize_language("es") == "es"
    assert normalize_language("fr") == "en"
    assert translate("Launch Game") == "Launch Game"
    assert translate("Launch Game", "es") == "Iniciar juego"


def test_static_gui_text_literals_are_in_translation_tables():
    gui = Path(__file__).parents[1] / "nwnmods" / "gui.py"
    source = gui.read_text(encoding="utf-8")
    tree = ast.parse(source)
    literals = []
    untranslated_dialog_text = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            call_name = node.func.attr if isinstance(node.func, ast.Attribute) else ""
            if isinstance(node.func, ast.Attribute) and node.func.attr == "_tr" and node.args:
                if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    literals.append(node.args[0].value)
            if isinstance(node.func, ast.Name) and node.func.id == "tr" and node.args:
                if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    literals.append(node.args[0].value)
            if isinstance(node.func, ast.Name) and node.func.id == "translate" and node.args:
                if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    literals.append(node.args[0].value)
            if call_name in {"showinfo", "showerror", "showwarning", "askyesno", "askyesnocancel",
                             "askstring", "askinteger", "askdirectory", "askopenfilename", "askopenfilenames"}:
                literals.extend(arg.value for arg in node.args
                                if isinstance(arg, ast.Constant) and isinstance(arg.value, str))
            for keyword in node.keywords:
                if (keyword.arg == "text" and isinstance(keyword.value, ast.Constant)
                        and isinstance(keyword.value.value, str) and keyword.value.value):
                    literals.append(keyword.value.value)
                if (keyword.arg == "title" and isinstance(keyword.value, ast.Constant)
                        and isinstance(keyword.value.value, str) and keyword.value.value):
                    literals.append(keyword.value.value)
            if call_name in {"showinfo", "showerror", "showwarning", "askyesno", "askyesnocancel",
                             "askstring", "askinteger", "askdirectory", "askopenfilename", "askopenfilenames"}:
                for arg in node.args[:2]:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        untranslated_dialog_text.append(arg.value)
                for keyword in node.keywords:
                    if (keyword.arg == "title" and isinstance(keyword.value, ast.Constant)
                            and isinstance(keyword.value.value, str)):
                        untranslated_dialog_text.append(keyword.value.value)

    missing = sorted(set(literals) - set(TEXTS["en"]))
    for value in missing:
        print(value)
    assert not missing, missing
    assert not untranslated_dialog_text, sorted(set(untranslated_dialog_text))


def test_language_setting_defaults_persists_and_recovers_invalid_values(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CFG", tmp_path / "config.json")
    assert config.load_cfg()["language"] == "en"

    saved = config.update_settings(True, "ask", False, True, False, language="es")
    assert saved["language"] == "es"
    assert config.load_cfg()["language"] == "es"

    config.save_cfg({**saved, "language": "fr"})
    assert config.load_cfg()["language"] == "en"