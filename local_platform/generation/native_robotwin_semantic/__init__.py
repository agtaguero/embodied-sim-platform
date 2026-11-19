"""Two-stage RoboTwin collection with task-owned semantic actor checks."""
from ..robotwin_shared import expert
from .contract import PROVIDER as PROVIDER, SCHEMA as SCHEMA, TASK_ROLES as TASK_ROLES, validate_recipe
from .state import SemanticState

def generate(spec, output_dir, emit):
    task = validate_recipe(spec["recipe"])
    from ..robotwin_generation_assets import guarded_generate

    def run(plan, directory, report):
        def semantic_factory(env):
            return SemanticState(env, task, expert.robot_entities(env.robot), env.scene.get_all_actors())
        return expert._generate(plan, directory, report, semantic_factory=semantic_factory)
    return guarded_generate(spec, output_dir, emit, run)
