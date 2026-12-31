from xml.etree import ElementTree

import pytest
import yaml

from LightAgent.skills import SkillManager


@pytest.mark.parametrize(
    "name,description,directory",
    [
        ("report", "Compare sales < 100 & costs > 50", "report"),
        ("R&D", "Summarize research", "research"),
        ("markup", "Convert <b>bold</b> text to Markdown", "markup"),
        ("files", "Read project files", "R&D"),
        ("entities", "Explain the literal text &amp;", "entities"),
    ],
)
def test_skills_xml_preserves_special_characters(tmp_path, name, description, directory):
    skill_dir = tmp_path / directory
    skill_dir.mkdir()
    skill_file = skill_dir / "SKILL.md"
    metadata = yaml.safe_dump({"name": name, "description": description})
    skill_file.write_text(f"---\n{metadata}---\nInstructions\n", encoding="utf-8")

    manager = SkillManager([str(tmp_path)])
    assert len(manager.discover_skills()) == 1

    root = ElementTree.fromstring(manager.get_skills_xml())
    skills = root.findall("skill")
    assert len(skills) == 1
    assert skills[0].findtext("name") == name
    assert skills[0].findtext("description") == description
    assert skills[0].findtext("location") == str(skill_file)


def test_skills_xml_preserves_plain_metadata(tmp_path):
    skill_dir = tmp_path / "plain"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: 报告\ndescription: 生成报告\n---\nInstructions\n",
        encoding="utf-8",
    )
    manager = SkillManager([str(tmp_path)])
    manager.discover_skills()

    assert manager.get_skills_xml() == (
        "<available_skills>\n"
        "  <skill>\n"
        "    <name>报告</name>\n"
        "    <description>生成报告</description>\n"
        f"    <location>{skill_dir / 'SKILL.md'}</location>\n"
        "  </skill>\n"
        "</available_skills>"
    )
