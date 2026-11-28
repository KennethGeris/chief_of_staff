from cos.agents.registry import agent_name, seed_agents_for_project, slugify
from cos.domain.enums import AgentRole


def test_slugify_and_agent_name_limits():
    assert slugify("Restaurant_Management!") == "restaurant-managem"
    name = agent_name("automation", "restaurant-management-app")
    assert len(name) <= 32
    assert name.startswith("automation-")


def test_project_seeds_pm_and_per_project_specialists(session, project):
    agents = seed_agents_for_project(session, project)
    names = {a.name for a in agents}
    roles = {a.role for a in agents}
    assert f"pm-{project.slug}" in names
    assert f"dev-{project.slug}" in names
    assert AgentRole.DEVELOPER.value in roles
    assert AgentRole.WRITER.value in roles
    assert all(a.project_id == project.id for a in agents)
