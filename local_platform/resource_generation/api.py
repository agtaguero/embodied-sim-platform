"""Discovery and lifecycle for qualified fixed-instance generation."""


def mount_resource_generation_api(app, generation, bindings):
    @app.get("/api/resource-generation/options")
    def options():
        return bindings.eligible_instances()

    @app.delete("/api/resource-generation/plans/{plan_id}")
    def archive_plan(plan_id: str):
        return generation.archive_plan(plan_id)
