"""Compose platform services without starting native runtimes on import."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
from fastapi import FastAPI
from local_platform.instance_paths import instance_directory
from local_platform.persistence.freeze import claim_application_root
from local_platform.persistence.postgres import application_connections
from local_platform.version import VERSION
from local_platform.runs.manager import Manager
from local_platform.runs.constants import ROOT
from local_platform.runs.api import mount_runs_api
from local_platform.runs.batches import install_routes as install_batch_routes
from .api import mount_platform_api
from .auth import load_token, mount_authentication
from .http import mount_frontend, mount_local_middleware
from .lifespan import application_lifespan, domain_runtime
from .model_api import mount_model_api


def create_app(data_dir: Path | None = None) -> FastAPI:
    directory = instance_directory(ROOT, data_dir)
    with ExitStack() as resources:
        resources.enter_context(claim_application_root(directory))
        with application_connections(resources):
            app = _compose(directory)
        app.state.domain_resources = resources.pop_all()
        return app


@contextmanager
def run_domain_controller(directory, cluster_service, ownership):
    """Start the same business consumers without constructing an HTTP app or a second reconciler."""
    # Transfer the pre-election root lock to the consumers. Retain it on
    # incomplete shutdown, just like create_app's domain resources.
    with ownership.pop_all() as resources:
        with application_connections(resources) as sessions:
            services = _compose(directory, external_controller=cluster_service)
        cluster_service.domain_sessions = sessions
        cluster_service.domain_resources = resources.pop_all()
    with domain_runtime(*services, on_closed=cluster_service.domain_resources.close):
        try:
            yield
        finally:
            cluster_service.detaching = True


def _compose(directory: Path, *, external_controller=None, public_app=None):
    from local_platform.cluster_execution.api import mount_cluster_execution_api
    from local_platform.cluster_execution.service import ClusterService
    from local_platform.generation_control.capabilities import declared_recipe

    cluster_execution = external_controller or ClusterService.from_environment(
        directory, lookup_recipe=declared_recipe
    )
    if cluster_execution is not None:
        from local_platform.models.cluster_qualification import ClusterModelQualifications
        from local_platform.model_entry.cluster import ClusterExternalModels
        from . import native_routing
        cluster_execution.attach_model_adapters(model_qualifications=ClusterModelQualifications(cluster_execution),
                                                external_models=ClusterExternalModels(cluster_execution),
                                                native_routing=native_routing)
    capacity = None
    if public_app is not None:
        from .public_dispatch import PublicCapacity
        capacity = PublicCapacity(cluster_execution)
    manager = Manager(directory, cluster_execution=cluster_execution, capacity=capacity)
    if cluster_execution and getattr(cluster_execution.executor.configuration, "release_model_qualifications", {}):
        manager.models.release_qualifications = cluster_execution.model_qualifications
    artifacts = getattr(cluster_execution.executor, "artifacts", None) if cluster_execution is not None else None
    manager.domain_files = artifacts.domain_files if artifacts is not None else None

    from local_platform.model_registry import Registry, mount_model_registry_api
    from local_platform.external_policy import ExternalSessions
    from local_platform.model_entry.control import VersionedModels
    from local_platform.model_entry.validation import ExternalValidations
    from local_platform.model_entry.cleanup import ExternalCleanup
    from local_platform.model_entry.api import mount_external_models_api
    model_registry = Registry(manager.directory)
    external_sessions = ExternalSessions(manager.directory)
    external_cleanup = ExternalCleanup(external_sessions, manager.compute_lock)
    external_validations = ExternalValidations(manager.directory, model_registry, external_sessions, manager.compute_lock, external_cleanup)
    manager.models = VersionedModels(manager.models, model_registry, external_sessions, external_validations, external_cleanup,
                                    identity=external_validations.current_identity)

    from local_platform.protocol_plans import ProtocolPlanService, mount_protocol_plans_api
    from local_platform.resources.api import mount_resource_api
    from local_platform.resources.service import ResourceService
    from local_platform.resource_files.service import ResourceFileService
    from local_platform.resource_files.api import mount_resource_files_api
    from local_platform.resource_files.packages import ResourcePackageService
    from local_platform.resource_files.package_api import mount_resource_packages_api
    from local_platform.resource_files.gc_api import mount_resource_gc_api
    from local_platform.asset_inspection.service import AssetInspectionService
    from local_platform.asset_inspection.api import mount_asset_inspection_api
    from local_platform.asset_capabilities.service import AssetCapabilityService
    from local_platform.asset_capabilities.api import mount_asset_capabilities_api
    from local_platform.scene_composition.service import SceneCompositionService
    from local_platform.scene_composition.api import mount_scene_composition_api
    from local_platform.composed_tasks.service import ComposedTaskService
    from local_platform.composed_tasks.api import mount_composed_tasks_api
    from local_platform.resource_execution.service import ResourceExecutionService
    from local_platform.resource_execution.api import mount_resource_execution_api
    from local_platform.data_assets.api import mount_data_assets_api
    from local_platform.data_assets.service import DataAssetService
    from local_platform.data_assets.published import PublishedDatasetAssets
    from local_platform.data_assets.composition import DatasetCompositionService
    from local_platform.data_assets.acquisition import OfficialAcquisitionService
    from local_platform.resource_evaluation.service import ResourceEvaluationService
    from local_platform.resource_evaluation.api import mount_resource_evaluation_api
    from local_platform.data_assets.rollout_api import mount_rollout_api
    from local_platform.data_assets.rollouts import RolloutAssets
    from local_platform.protocol_execution.service import ProtocolExecutionService
    from local_platform.protocol_execution.api import mount_protocol_execution_api
    from local_platform.robotwin_execution.model_registry import RoboTwinModelRegistry
    from local_platform.robocasa_execution.model_registry import RoboCasaModelRegistry
    from local_platform.generation_control.api import mount_generation_api
    from local_platform.generation_control.workbench import GenerationWorkbench, mount_generation_workbench_api
    from local_platform.generation.catalog import get_catalog as generation_catalog
    from local_platform.generation.catalog import resolve_recipe as resolve_generation_recipe
    from local_platform.generation_control.preview import mount_preview_api
    from local_platform.generation_batches.controls import BatchMutationGate, ControlledGenerationService
    from local_platform.generation_batches.service import BatchService
    from local_platform.generation_batches.api import mount_generation_batches_api
    from local_platform.generation.capture import mount_capture_api
    from local_platform.generation.capture_admission import get_catalog as capture_admission_catalog, selected_catalog
    from local_platform.composed_capture.service import ComposedCaptureService, mount_initial_state_api
    batch_gate = BatchMutationGate()
    generation = ControlledGenerationService(manager, lambda: generation_catalog(manager.config(), data_root=manager.directory),
        recipe_resolver=lambda recipe_id: resolve_generation_recipe(manager.config(), recipe_id, data_root=manager.directory),
        display_loader=generation_catalog, batch_gate=batch_gate)
    resources = ResourceService(manager.directory)
    from local_platform.benchmark_resources.service import BenchmarkResources
    from local_platform.benchmark_resources.api import mount_benchmark_resources_api
    published = None
    if catalog_file := os.environ.get("SIM_PLATFORM_BENCHMARK_CATALOGS_FILE"):
        from local_platform.benchmark_resources.published import PublishedCatalogs
        if artifacts is None:
            raise ValueError("Published benchmark catalogues require project object storage")
        published = PublishedCatalogs(artifacts, catalog_file)
    benchmark_resources = BenchmarkResources(manager, published=published)
    resource_execution = ResourceExecutionService(resources, manager.directory, capacity=manager.compute_lock)
    resource_files = ResourceFileService(resources, manager.directory, blob_root=os.environ.get("SIM_PLATFORM_RESOURCE_BLOBS"),
                                         domain_files=manager.domain_files)
    resource_packages = ResourcePackageService(resource_files)
    asset_inspection = AssetInspectionService(resource_files, manager.directory, capacity=manager.compute_lock)
    asset_capabilities = AssetCapabilityService(resource_files, asset_inspection)
    scene_composition = SceneCompositionService(resource_files, manager.directory, capacity=manager.compute_lock)
    if asset_inspection.jobs is not None:
        from local_platform.asset_inspection.jobs import InspectionJobs
        scene_composition.jobs = InspectionJobs(scene_composition)
        asset_inspection.jobs.services["scene"] = scene_composition
    composed_tasks = ComposedTaskService(resource_files, manager.directory, capacity=manager.compute_lock)
    from local_platform.benchmark_resources.workflow import BenchmarkWorkflow
    from local_platform.benchmark_resources.workflow_api import mount_benchmark_workflow_api
    benchmark_workflow = BenchmarkWorkflow(benchmark_resources, resource_files, composed_tasks)
    capture = ComposedCaptureService(manager, generation, composed_tasks=composed_tasks,
        catalog=lambda: capture_admission_catalog(generation.catalog(), manager.config()),
        recipe_catalog=lambda identifier: selected_catalog(identifier, manager.config(), data_root=manager.directory))
    if cluster_execution is not None and getattr(cluster_execution.executor.configuration, "generation_publication", None):
        from local_platform.persistence.domain import selected_backend
        if external_controller is None or selected_backend() != "postgresql":
            raise ValueError("Generation publication requires the split PostgreSQL API and orchestrator")
    if external_controller is not None and cluster_execution.executor.configuration.artifact_backend == "s3":
        from local_platform.persistence.domain import selected_backend
        if selected_backend() == "postgresql":
            from local_platform.generation_control.capture_requests import CaptureRequests
            from local_platform.generation_control.import_requests import DatasetImports
            from local_platform.generation_control.plan_checks import GenerationPlanChecks
            from local_platform.generation_control.validation_requests import NativeExportRegistrations
            from local_platform.persistence.business_queue import BusinessQueue
            generation.import_requests = DatasetImports(generation)
            generation.plan_checks = GenerationPlanChecks(generation, BusinessQueue(cluster_execution.executor.store))
            generation.validation_requests = NativeExportRegistrations(generation, cluster_execution.executor.store)
            if cluster_execution.executor.configuration.generation_publication is not None:
                from local_platform.generation_control.releases import GenerationReleases
                generation.releases = GenerationReleases(generation, cluster_execution)
            if getattr(manager.compute_lock, "public_admission", False) is True:
                capture = CaptureRequests(capture)
            else:
                from local_platform.generation_control.capture_controller import CaptureController
                capture = CaptureController(capture)
    data_assets = DataAssetService(manager.directory)
    official_acquisitions = OfficialAcquisitionService(data_assets, manager.directory, capacity=manager.compute_lock)
    resource_evaluation = ResourceEvaluationService(manager, composed_tasks)
    manager.register_run_handler("qualified_composed_instances", resource_evaluation)
    dataset_assets = PublishedDatasetAssets(data_assets, generation, resources)
    rollout_assets = RolloutAssets(data_assets, manager)
    generation_workbench = GenerationWorkbench(generation)
    generation_batches = BatchService(manager, generation, data_assets, dataset_assets, resources.repository, batch_gate)
    batch_gate.attach(generation_batches)
    protocol_plans = ProtocolPlanService(manager.directory)
    dataset_compositions = DatasetCompositionService(data_assets, dataset_assets)
    protocol_execution = ProtocolExecutionService(manager, protocol_plans)
    robotwin_models = RoboTwinModelRegistry(manager)
    manager.models.legacy.attach_native_registry(robotwin_models)
    robocasa_models = RoboCasaModelRegistry(manager)
    manager.models.legacy.attach_native_registry(robocasa_models)
    from local_platform.robodojo.service import RoboDojoExecutionService
    from local_platform.robodojo.api import mount_robodojo_execution_api
    robodojo_execution = RoboDojoExecutionService(manager, protocol_plans)
    from local_platform.maniskill_execution.service import ManiSkillExecutionService
    from local_platform.maniskill_execution.api import mount_maniskill_execution_api
    maniskill_execution = ManiSkillExecutionService(manager, protocol_plans)
    from local_platform.simpler_execution.service import SimplerExecutionService
    from local_platform.simpler_execution.api import mount_simpler_execution_api
    simpler_execution = SimplerExecutionService(manager, protocol_plans)
    from local_platform.robotwin_serial.service import RoboTwinSerialService
    from local_platform.robotwin_serial.api import mount_robotwin_serial_api
    robotwin_serial_execution = RoboTwinSerialService(manager, protocol_plans, robotwin_models)
    from local_platform.robocasa_serial.service import RoboCasaSerialService
    from local_platform.robocasa_serial.api import mount_robocasa_serial_api
    robocasa_serial_execution = RoboCasaSerialService(manager, protocol_plans, robocasa_models)
    from local_platform.libero_execution.service import LiberoExecutionService
    from local_platform.libero_execution.api import mount_libero_execution_api
    libero_execution = LiberoExecutionService(manager, protocol_plans)
    from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle, mount_evaluation_lifecycle_api
    lifecycle, protocol_plans, wrapped = bind_evaluation_lifecycle(
        manager, protocol_plans, protocol_execution=protocol_execution, robodojo_execution=robodojo_execution,
        maniskill_execution=maniskill_execution, simpler_execution=simpler_execution,
        robotwin_serial_execution=robotwin_serial_execution, robocasa_serial_execution=robocasa_serial_execution,
        libero_execution=libero_execution)
    protocol_execution, robodojo_execution = wrapped["protocol_execution"], wrapped["robodojo_execution"]
    maniskill_execution, simpler_execution = wrapped["maniskill_execution"], wrapped["simpler_execution"]
    robotwin_serial_execution = wrapped["robotwin_serial_execution"]
    robocasa_serial_execution = wrapped["robocasa_serial_execution"]
    libero_execution = wrapped["libero_execution"]
    for source_kind, service in (("protocol_cases", protocol_execution), ("robodojo_native", robodojo_execution),
                                 ("maniskill_native", maniskill_execution), ("simpler_native", simpler_execution),
                                 ("robotwin_serial_native", robotwin_serial_execution),
                                 ("robocasa_serial_native", robocasa_serial_execution), ("libero_native", libero_execution)):
        manager.register_run_handler(source_kind, service)
    from local_platform.composed_evaluations.service import ComposedEvaluationService
    from local_platform.composed_evaluations.api import mount_composed_evaluations_api
    composed_evaluations = ComposedEvaluationService(manager, protocol_plans, protocol_execution)
    composed_evaluations = lifecycle.bind_composed(composed_evaluations)
    from local_platform.evaluation.comparison.service import EvaluationComparisonService
    from local_platform.evaluation.comparison.reports import ComparisonReportStore
    from local_platform.evaluation.comparison.api import mount_evaluation_comparison_api
    report_cache = None
    if getattr(manager.store.db, "dialect", None) == "postgresql":
        from local_platform.evaluation.comparison.shared_reports import SharedReportCache
        report_cache = SharedReportCache(manager.store.db.sessions)
    evaluation_comparison = ComparisonReportStore(EvaluationComparisonService(manager.store, manager),
                                                 manager.directory / "comparison-reports", shared=report_cache)

    if cluster_execution is not None:
        cluster_execution.external_models.attach_registry(model_registry)
        if public_app is None:
            cluster_execution.inspection_services = (asset_inspection, scene_composition)
    services = (manager, resource_evaluation, dataset_assets, resources, data_assets,
        ((cluster_execution,) if cluster_execution is not None and external_controller is None else ())
        + (scene_composition, asset_inspection, composed_tasks, resource_execution,
         robotwin_models, robocasa_models, rollout_assets, generation, dataset_compositions,
         official_acquisitions, capture, generation_batches)
        + ((generation.import_requests, generation.plan_checks, generation.validation_requests)
           if generation.import_requests is not None else ()))

    if public_app is None:
        if external_controller is not None:
            return services
        app = FastAPI(title="Sim Platform · 本地仿真工作台", version=VERSION, lifespan=application_lifespan(*services))
        mount_authentication(app, load_token(manager.directory))
    else:
        app = public_app
    app.state.manager = manager
    app.state.model_registry = model_registry
    app.state.external_validations = external_validations
    mount_model_registry_api(app, model_registry, validate=external_validations.submit, current_identity=external_validations.current_identity)
    mount_external_models_api(app, external_validations)
    from local_platform.execution_capacity.api import mount_execution_capacity_api
    mount_execution_capacity_api(app, manager.compute_lock)
    app.state.cluster_execution = cluster_execution
    from local_platform.persistence.domain import selected_backend
    from local_platform.persistence.postgres import credential_path
    mount_cluster_execution_api(app, cluster_execution, split=public_app is not None,
                                history_credential=credential_path() if selected_backend() == "postgresql" else None)
    app.state.generation = generation
    app.state.capture = capture
    app.state.resources = resources
    app.state.benchmark_resources = benchmark_resources
    app.state.benchmark_workflow = benchmark_workflow
    app.state.resource_execution = resource_execution
    app.state.resource_files = resource_files
    app.state.resource_packages = resource_packages
    app.state.asset_inspection = asset_inspection
    app.state.asset_capabilities = asset_capabilities
    app.state.scene_composition = scene_composition
    app.state.composed_tasks = composed_tasks
    app.state.data_assets = data_assets
    app.state.official_acquisitions = official_acquisitions
    app.state.resource_evaluation = resource_evaluation
    app.state.rollout_assets = rollout_assets
    app.state.generation_batches = generation_batches
    app.state.dataset_assets = dataset_assets
    app.state.protocol_plans = protocol_plans
    app.state.evaluation_lifecycle = lifecycle
    app.state.protocol_execution = protocol_execution
    app.state.robotwin_models = robotwin_models
    app.state.robodojo_execution = robodojo_execution
    app.state.maniskill_execution = maniskill_execution
    app.state.simpler_execution = simpler_execution
    app.state.robotwin_serial_execution = robotwin_serial_execution
    app.state.robocasa_serial_execution = robocasa_serial_execution
    app.state.libero_execution = libero_execution
    app.state.robocasa_models = robocasa_models
    app.state.composed_evaluations = composed_evaluations
    app.state.evaluation_comparison = evaluation_comparison
    mount_evaluation_comparison_api(app, evaluation_comparison)
    mount_protocol_plans_api(app, protocol_plans)
    mount_evaluation_lifecycle_api(app, lifecycle)
    app.state.dataset_compositions = dataset_compositions
    mount_protocol_execution_api(app, protocol_execution)
    mount_robodojo_execution_api(app, robodojo_execution)
    mount_maniskill_execution_api(app, maniskill_execution)
    mount_simpler_execution_api(app, simpler_execution)
    mount_robotwin_serial_api(app, robotwin_serial_execution)
    mount_robocasa_serial_api(app, robocasa_serial_execution)
    mount_libero_execution_api(app, libero_execution)
    mount_composed_evaluations_api(app, composed_evaluations)
    mount_resource_api(app, resources)
    mount_benchmark_resources_api(app, benchmark_resources)
    mount_benchmark_workflow_api(app, benchmark_workflow)
    mount_resource_execution_api(app, resource_execution)
    mount_resource_files_api(app, resource_files)
    mount_resource_packages_api(app, resource_packages)
    mount_resource_gc_api(app, resource_files.gc, install_middleware=public_app is None)
    mount_asset_inspection_api(app, asset_inspection)
    mount_asset_capabilities_api(app, asset_capabilities)
    mount_scene_composition_api(app, scene_composition)
    mount_composed_tasks_api(app, composed_tasks)
    mount_data_assets_api(app, data_assets)
    mount_generation_api(app, generation)
    app.state.generation_workbench = generation_workbench
    mount_generation_workbench_api(app, generation_workbench)
    mount_resource_evaluation_api(app, resource_evaluation)
    mount_rollout_api(app, rollout_assets)
    mount_generation_batches_api(app, generation_batches)
    mount_preview_api(app, generation)
    mount_initial_state_api(app, capture)
    mount_capture_api(app, capture)
    if getattr(capture, "durable_commands", False) is True:
        from local_platform.generation_control.capture_requests import mount_capture_requests
        mount_capture_requests(app, capture)
    if public_app is None:
        mount_local_middleware(app)
    mount_platform_api(app, manager, generation)
    mount_runs_api(app, manager)
    mount_model_api(app, manager, robotwin_models, robocasa_models)
    install_batch_routes(app, manager)
    mount_frontend(app)
    return app
