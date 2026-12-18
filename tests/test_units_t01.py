from proofline import gates


def test_failing_test_files_maps_ids_to_files():
    ids = ['tests/test_a.py::test_x', 'tests/test_a.py::test_y', 'tests/test_b.py::TestC::test_z']
    assert hasattr(gates, 'failing_test_files'), 'gates.failing_test_files is missing'
    assert gates.failing_test_files(ids) == ['tests/test_a.py', 'tests/test_b.py']


def test_failing_test_files_none_without_file_part():
    assert gates.failing_test_files(['tests/test_a.py::test_x', '::test_y']) is None


def test_failing_test_files_none_over_twenty_files():
    ids = [f'tests/test_{i}.py::test_x' for i in range(21)]
    assert gates.failing_test_files(ids) is None


def test_failing_test_files_twenty_files_ok():
    ids = [f'tests/test_{i}.py::test_x' for i in range(20)]
    assert len(gates.failing_test_files(ids)) == 20
