"""Run source kinds are owned by explicitly registered services."""
import pytest

from local_platform.runs.manager import Manager, NATIVE_SOURCES


def test_each_known_source_kind_has_at_most_one_handler_registered_before_start(tmp_path):
    manager = Manager(tmp_path)
    try:
        service = object()
        manager.register_run_handler("libero_native", service)
        assert manager.run_handlers == {"libero_native": service}
        assert manager._native_execution_service("libero_native") is service
        assert manager._native_execution_service("protocol_cases") is None
        with pytest.raises(ValueError, match="already has a handler"):
            manager.register_run_handler("libero_native", object())
        for unknown in ("robotwin_native", "robocasa_native_stream", "generic_run", None):
            with pytest.raises(ValueError, match="Unknown run source kind"):
                manager.register_run_handler(unknown, object())
        manager._started = True
        with pytest.raises(RuntimeError, match="before the manager starts"):
            manager.register_run_handler("simpler_native", object())
        assert "robotwin_native" not in NATIVE_SOURCES
    finally:
        manager._started = False
        manager.store.db.close(); manager.models.db.close()


def test_the_app_registers_every_native_kind_and_its_model_registries(tmp_path):
    from local_platform.app.factory import create_app
    app = create_app(tmp_path)
    manager = app.state.manager
    try:
        assert set(manager.run_handlers) == NATIVE_SOURCES | {"protocol_cases", "qualified_composed_instances"}
        assert manager.run_handlers["qualified_composed_instances"] is app.state.resource_evaluation
        assert manager.models.legacy.native_registries == (app.state.robotwin_models, app.state.robocasa_models)
        with pytest.raises(ValueError, match="already attached"):
            manager.models.legacy.attach_native_registry(app.state.robotwin_models)
    finally:
        for connection in (manager.store.db, manager.models.db, app.state.resources.repository.db,
                           app.state.data_assets.repository.db):
            connection.close()
