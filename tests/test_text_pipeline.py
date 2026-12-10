"""Тесты текстового конвейера (без микрофона, модели и GUI):
    python -m unittest discover -s tests -v
"""
import sys
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dictation.commands import ActionType, CommandParser, load_macros, strip_auto_punctuation  # noqa: E402
from dictation.config import AppConfig  # noqa: E402
from dictation.formatter import Formatter, Op, expand_placeholders  # noqa: E402
from dictation.postprocessor import PostProcessor  # noqa: E402
from dictation.vocabulary import build_initial_prompt, load_vocabularies  # noqa: E402

VOCAB = load_vocabularies([ROOT / "data" / "medical_vocabulary.json"])
MACROS = load_macros([ROOT / "data" / "macros.json"])


class Pipeline:
    def __init__(self, strip=True):
        self.parser = CommandParser(MACROS, strip_punctuation=strip)
        self.fmt = Formatter(PostProcessor(VOCAB), trust_text_punctuation=not strip)

    def text(self, *utterances):
        out = ""
        for u in utterances:
            for op in self.fmt.render(self.parser.parse(u)):
                if op.kind == "text":
                    out += op.value
                else:
                    out += f"<{op.kind}:{op.value}>"
        return out


class TestCommands(unittest.TestCase):
    def test_punctuation_commands(self):
        p = Pipeline()
        self.assertEqual(
            p.text("печень не увеличена точка контуры ровные запятая эхогенность обычная точка"),
            "Печень не увеличена. Контуры ровные, эхогенность обычная.")

    def test_longest_match(self):
        self.assertEqual(Pipeline().text("первое точка с запятой второе"), "Первое; второе")

    def test_whisper_punctuation_stripped(self):
        self.assertEqual(Pipeline().text("Печень не увеличена. Контуры ровные."),
                         "Печень не увеличена контуры ровные")

    def test_decimal_kept(self):
        self.assertEqual(Pipeline().text("размер 12,5 миллиметров"), "Размер 12,5 мм")

    def test_literal_escape(self):
        self.assertEqual(Pipeline().text("болезненность в буквально точка Мак бурнея"),
                         "Болезненность в точка Мак-Бурнея")

    def test_newline_and_paragraph(self):
        self.assertEqual(Pipeline().text("жалоб нет новая строка ад в норме новый абзац далее"),
                         "Жалоб нет\nАД в норме\n\nДалее")

    def test_edit_keys(self):
        self.assertEqual(Pipeline().text("ошибка удалить слово верно"),
                         "Ошибка<key:delete_word>верно")
        self.assertEqual(Pipeline().text("отменить ввод"), "<key:undo>")

    def test_dash_and_brackets(self):
        self.assertEqual(Pipeline().text("гепатомегалия тире умеренная открыть скобку 2 сантиметра закрыть скобку"),
                         "Гепатомегалия — умеренная (2 см)")

    def test_context_across_utterances(self):
        p = Pipeline()
        self.assertEqual(p.text("жалобы на боль", "в правом подреберье точка", "тошнота"),
                         "Жалобы на боль в правом подреберье. Тошнота")


class TestFillers(unittest.TestCase):
    def test_fillers_removed(self):
        p = Pipeline()
        self.assertEqual(p.text("Угу."), "")
        self.assertEqual(Pipeline().text("Ммм, печень не увеличена. Э-э, размер 12 миллиметров."),
                         "Печень не увеличена размер 12 мм")
        self.assertEqual(Pipeline().text("ааа эээ хм АД 120 на 80"), "АД 120/80")

    def test_real_words_kept(self):
        self.assertEqual(Pipeline().text("печень а также почки без изменений"), "Печень а также почки без изменений")
        self.assertEqual(Pipeline().text("ум ясный, ну в целом норма"), "Ум ясный ну в целом норма")
        self.assertEqual(Pipeline().text("размер 5 мм"), "Размер 5 мм")
        self.assertEqual(Pipeline().text("буквально угу"), "Угу")

    def test_single_letter_sentence_start(self):
        p = Pipeline()
        self.assertEqual(p.text("печень в норме", "А также почки"), "Печень в норме а также почки")


class TestPostprocessing(unittest.TestCase):
    def test_blood_pressure_and_pulse(self):
        self.assertEqual(
            Pipeline().text("ад 130 на 85 миллиметров ртутного столба запятая пульс 72 удара в минуту точка"),
            "АД 130/85 мм рт. ст., пульс 72 уд/мин.")

    def test_dimensions(self):
        self.assertEqual(Pipeline().text("образование 12 на 15 на 20 миллиметров"),
                         "Образование 12×15×20 мм")

    def test_terms(self):
        self.assertEqual(Pipeline().text("статус локалис холидох не расширен"),
                         "Status localis холедох не расширен")
        self.assertEqual(Pipeline().text("гипо эхо генное образование"), "Гипоэхогенное образование")
        self.assertEqual(Pipeline().text("чашечно лоханочная система не расширена"),
                         "Чашечно-лоханочная система не расширена")

    def test_units(self):
        self.assertEqual(Pipeline().text("температура 37,2 градуса цельсия сатурация 97 процентов"),
                         "Температура 37,2 °C сатурация 97%")
        self.assertEqual(Pipeline().text("аторвастатин 20 миллиграмм per os"), "Аторвастатин 20 мг per os")


class TestMacros(unittest.TestCase):
    def test_exact_and_prefix(self):
        p = CommandParser(MACROS)
        for phrase in ("шаблон нормы", "Вставить шаблон нормы.", "Раздел жалобы."):
            acts = p.parse(phrase)
            self.assertEqual(len(acts), 1, phrase)
            self.assertIs(acts[0].type, ActionType.MACRO)

    def test_fuzzy(self):
        acts = CommandParser(MACROS).parse("Раздел жалоба")
        self.assertIs(acts[0].type, ActionType.MACRO)

    def test_no_false_positive(self):
        acts = CommandParser(MACROS).parse("норма")
        self.assertIs(acts[0].type, ActionType.TEXT)

    def test_section_then_dictation(self):
        self.assertEqual(Pipeline().text("печень в норме точка", "раздел заключение", "патологии не выявлено"),
                         "Печень в норме.\nЗАКЛЮЧЕНИЕ: Патологии не выявлено")

    def test_placeholders(self):
        self.assertEqual(expand_placeholders("Дата: {дата}", datetime(2026, 12, 9, 14, 5)), "Дата: 09.12.2026")


class TestLiveAgreement(unittest.TestCase):
    def test_stable_prefix(self):
        from dictation.live_insert import stable_prefix
        self.assertEqual(stable_prefix("Печень", "Печень не"), "Печень ")
        self.assertEqual(stable_prefix("Печень не", "Печень не"), "Печень не")        # пауза — слово подтверждено
        self.assertEqual(stable_prefix("Печень не увели", "Печень не увеличена"), "Печень не ")
        self.assertEqual(stable_prefix("АД 130 на", "АД 130/85 мм"), "АД ")
        self.assertEqual(stable_prefix("Печень", "Почки"), "")

    def test_reconcile(self):
        from dictation.live_insert import reconcile
        ops = reconcile("Печень не увеличена ", [Op("text", "Печень не увеличена.")])
        self.assertEqual([(o.kind, o.value) for o in ops], [("key", "backspace"), ("text", ".")])


class TestMisc(unittest.TestCase):
    def test_strip(self):
        self.assertEqual(strip_auto_punctuation("Ритм синусовый. ЧСС 72, ЭКГ — норма!"),
                         "ритм синусовый ЧСС 72 ЭКГ норма")

    def test_prompt_limit(self):
        prompt = build_initial_prompt("Протокол.", VOCAB.prompt_terms, 60)
        self.assertTrue(prompt.startswith("Протокол. ЭКГ"))
        self.assertLessEqual(int(len(prompt) / 2.2) + 1, 60)

    def test_config_loads(self):
        cfg = AppConfig.load(ROOT / "config.json")
        self.assertIn(cfg.active_profile, cfg.profiles)
        for prof in cfg.profiles.values():
            for p in prof.vocabularies + prof.macros:
                self.assertTrue(cfg.resolve(p).exists(), p)


if __name__ == "__main__":
    unittest.main()
