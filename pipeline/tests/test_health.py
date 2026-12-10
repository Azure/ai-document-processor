import json
import health


def test_health_reports_only_runtime_inventory(monkeypatch):
    monkeypatch.setenv('BUILD_COMMIT', 'tested-commit')
    monkeypatch.setenv('AZURE_APPCONFIG_CONNECTION_STRING', 'must-not-appear')
    monkeypatch.setattr(health.metadata, 'version', lambda package: '1.2.3')
    response = health.health.build().get_user_function()(None)
    assert response.status_code == 200
    value = json.loads(response.get_body())
    assert value['build_commit'] == 'tested-commit'
    assert set(value['packages']) == set(health.PACKAGES)
    assert 'must-not-appear' not in response.get_body().decode()


def test_missing_runtime_package_is_unhealthy(monkeypatch):
    monkeypatch.setenv('BUILD_COMMIT', 'tested-commit')
    def missing(package):
        raise health.metadata.PackageNotFoundError(package)
    monkeypatch.setattr(health.metadata, 'version', missing)
    response = health.health.build().get_user_function()(None)
    assert response.status_code == 503
