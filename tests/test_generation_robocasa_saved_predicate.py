from types import SimpleNamespace

import numpy as np
import pytest

from scripts.validation import audit_robocasa_saved_predicate as module


def environment(*, contact=(1, 2), distance=.3, xy=.06):
    obj = SimpleNamespace(contact_geoms=['object'])
    container = SimpleNamespace(contact_geoms=['container'])
    counter = SimpleNamespace(contact_geoms=['counter'])
    model = SimpleNamespace(geom_name2id={'object': 1, 'container': 2, 'counter': 3}.__getitem__)
    contacts = [] if contact is None else [SimpleNamespace(geom1=contact[0], geom2=contact[1])]
    data = SimpleNamespace(ncon=len(contacts), contact=contacts,
                           body_xpos=np.array([[0., 0., 0.], [xy, 0., 0.]]),
                           site_xpos=np.array([[0., 0., distance]]))
    return SimpleNamespace(objects={'obj': obj, 'container': container}, counter=counter,
                           obj_body_id={'obj': 0, 'container': 1},
                           robots=[SimpleNamespace(eef_site_id={'right': 0})],
                           sim=SimpleNamespace(model=model, data=data))


@pytest.mark.parametrize('task', ['PickPlaceCounterToStove', 'PickPlaceStoveToCounter'])
@pytest.mark.parametrize('contact,distance,xy,expected', [
    ((1, 2), .3, .06, True), ((2, 1), .3, .06, True),
    (None, .3, .06, False), ((1, 3), .3, .06, False),
    ((1, 2), .25, .06, False), ((1, 2), .3, .07, False),
])
def test_stove_success_requires_exact_contact_groups_and_strict_distances(task, contact, distance, xy, expected):
    assert module.independent_predicate(environment(contact=contact, distance=distance, xy=xy), task)['success'] is expected


def test_cabinet_uses_selected_counter_and_has_no_container_xy_condition():
    assert module.independent_predicate(environment(contact=(3, 1), xy=100), 'PickPlaceCabinetToCounter')['success']
    assert not module.independent_predicate(environment(contact=(1, 2)), 'PickPlaceCabinetToCounter')['success']
    assert not module.independent_predicate(environment(contact=(1, 3), distance=.25), 'PickPlaceCabinetToCounter')['success']


def test_unknown_task_is_not_silently_given_another_native_predicate():
    with pytest.raises(ValueError, match='Unsupported'):
        module.independent_predicate(environment(), 'OpenDrawer')
