from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from ordivon_harness.gateway_execution_port import (
    GatewayCapabilityStanding,
    GatewayExecutionResult,
)
from ordivon_harness.user_browser_gateway import (
    UserBrowserGatewayConfig,
    UserBrowserGatewayController,
)


class FakePort:
    def __init__(
        self, payload: dict, *, contexts=('limited', 'elevated', 'active_user'),
        resolved_result=None, resolved_stdout='', resolved_stderr='',
    ):
        self.payload = payload
        self.contexts = tuple(contexts)
        self.requests = []
        self.resolved_requests = []
        self.resolved_result = resolved_result
        self.resolved_stdout = resolved_stdout
        self.resolved_stderr = resolved_stderr

    def capability_standing(self, capability):
        assert capability == 'execution.windows'
        return GatewayCapabilityStanding(
            capability=capability,
            configured=True,
            available=True,
            contexts=self.contexts,
            projection_digest='sha256:' + '9' * 64,
        )

    def execute(self, request):
        self.requests.append(request)
        return GatewayExecutionResult(
            operation_ref='ordivon-exec:v1:runtime.windows:job-1',
            native_id='job-1',
            state='succeeded',
            exit_code=0,
            artifact_ids=('attempt-1.stdout',),
            recovery_required=False,
        )

    def resolve_terminal(self, request):
        self.resolved_requests.append(request)
        return self.resolved_result

    def read_stdout(self, result):
        if result is self.resolved_result:
            return self.resolved_stdout
        return json.dumps(self.payload, sort_keys=True) + '\n'

    def read_stderr(self, result):
        assert result is self.resolved_result
        return self.resolved_stderr


def config():
    return UserBrowserGatewayConfig(
        workspace_id='ws-user-browser-prod',
        powershell_path=r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe',
        driver_path=r'C:\ProgramData\Ordivon\chat-ingress\windows_user_browser_chatgpt.ps1',
        proxy_url='http://127.0.0.1:19081',
        linux_stage_root='/mnt/c/ProgramData/Ordivon/chat-ingress',
        windows_stage_root=r'C:\ProgramData\Ordivon\chat-ingress',
    )


def test_materialize_is_fixed_to_active_user_windows_execution():
    payload = {
        'schemaVersion': 1,
        'kind': 'ordivon.windows-user-browser-attempt',
        'effectId': 'effect-1',
        'standing': 'bound',
        'providerResource': 'https://chatgpt.com/c/abc',
        'evidenceDigest': 'sha256:' + '2' * 64,
        'detail': 'provider-bound',
        'providerEffectAttempted': True,
    }
    port = FakePort(payload)
    controller = UserBrowserGatewayController(port, config())
    result = controller.materialize(
        effect_id='effect-1',
        request_digest='sha256:' + '1' * 64,
        prompt_path='/mnt/c/ProgramData/Ordivon/chat-ingress/prompts/p.txt',
        prompt_digest='sha256:' + '3' * 64,
    )
    assert result == payload
    req = port.requests[0]
    assert req.capability == 'execution.windows'
    assert req.context == 'active_user'
    assert req.workspace_id == 'ws-user-browser-prod'
    assert req.executable.endswith('powershell.exe')
    assert '-Mode' in req.args and 'materialize' in req.args
    i=req.args.index('-PromptPath')
    assert req.args[i+1] == r'C:\ProgramData\Ordivon\chat-ingress\prompts\p.txt'
    assert req.request_id.startswith('user-browser:materialize:')



def test_materialize_holds_before_runtime_when_active_user_is_not_advertised():
    payload = {
        'schemaVersion': 1,
        'kind': 'ordivon.windows-user-browser-attempt',
        'effectId': 'unused',
        'standing': 'bound',
        'providerResource': 'https://chatgpt.com/c/unused',
        'evidenceDigest': 'sha256:' + '2' * 64,
        'detail': 'unused',
        'providerEffectAttempted': True,
    }
    port = FakePort(payload, contexts=('limited', 'elevated'))
    controller = UserBrowserGatewayController(port, config())
    result = controller.materialize(
        effect_id='effect-held',
        request_digest='sha256:' + '1' * 64,
        prompt_path='/mnt/c/ProgramData/Ordivon/chat-ingress/prompts/p.txt',
        prompt_digest='sha256:' + '3' * 64,
    )
    assert result['standing'] == 'pre-effect-failed'
    assert result['providerEffectAttempted'] is False
    assert result['providerResource'] is None
    assert result['requiredContext'] == 'active_user'
    assert result['observedContexts'] == ['limited', 'elevated']
    assert result['evidenceDigest'].startswith('sha256:')
    assert port.requests == []


def test_classify_reports_context_unavailable_without_windows_execution():
    port = FakePort({}, contexts=('limited', 'elevated'))
    controller = UserBrowserGatewayController(port, config())
    result = controller.classify()
    assert result['standing'] == 'CONTEXT_UNAVAILABLE'
    assert result['providerEffectAttempted'] is False
    assert result['requiredContext'] == 'active_user'
    assert result['observedContexts'] == ['limited', 'elevated']
    assert port.requests == []

def test_effect_identity_mismatch_fails_closed():
    payload = {
        'schemaVersion': 1,
        'kind': 'ordivon.windows-user-browser-attempt',
        'effectId': 'other-effect',
        'standing': 'pre-effect-failed',
        'providerResource': None,
        'evidenceDigest': 'sha256:' + '2' * 64,
        'detail': 'hold',
        'providerEffectAttempted': False,
    }
    controller = UserBrowserGatewayController(FakePort(payload), config())
    with pytest.raises(RuntimeError, match='effect identity'):
        controller.materialize(
            effect_id='effect-1',
            request_digest='sha256:' + '1' * 64,
            prompt_path='/mnt/c/ProgramData/Ordivon/chat-ingress/prompts/p.txt',
            prompt_digest='sha256:' + '3' * 64,
        )


def test_windows_driver_exports_session_state_without_challenge_interaction():
    script = (Path(__file__).resolve().parents[1] / 'scripts' / 'windows_user_browser_chatgpt.ps1').read_text()
    lower = script.lower()
    assert 'prompt-textarea' in script
    assert 'InvokePattern' in script
    assert 'providerEffectAttempted' in script
    assert 'CHALLENGE_GATED' in script
    assert "'session-export'" in script
    assert 'Storage.getCookies' in script
    assert 'rawCredentialProjected=$false' in script
    assert 'sendAttempted=$false' in script
    assert "'--remote-debugging-address=127.0.0.1'" in script
    assert "'--user-data-dir='+$clone" in script
    for forbidden in (
        'captcha',
        'turnstile',
        'click challenge',
        'verify you are human".invoke',
    ):
        assert forbidden not in lower


def test_session_export_uses_sanitized_stage_specific_cdp_failures():
    script = (Path(__file__).resolve().parents[1] / 'scripts' / 'windows_user_browser_chatgpt.ps1').read_text()
    assert "'cdp-target-list-failed'" in script
    assert "'cdp-cookie-read-failed'" in script
    assert "'no-eligible-state'" in script
    export_fn = script.split('function Export-PrivateChatSession', 1)[1].split('function Emit-OutputObservation', 1)[0]
    assert '$_.Exception.Message' not in export_fn


def test_session_export_cdp_clone_user_data_dir_has_no_argument_splitting_space():
    script = (Path(__file__).resolve().parents[1] / 'scripts' / 'windows_user_browser_chatgpt.ps1').read_text()
    assert "$clone=Join-Path $scratch 'UserData'" in script
    assert "$clone=Join-Path $scratch 'User Data'" not in script
    assert "'--remote-debugging-port=0'" in script
    assert "('--user-data-dir='+$clone)" in script


def test_session_export_branch_is_top_level_before_observe_release_dispatch():
    script = (Path(__file__).resolve().parents[1] / 'scripts' / 'windows_user_browser_chatgpt.ps1').read_text()
    export_dispatch = "if($Mode -eq 'session-export'){"
    observe_dispatch = "if($Mode -eq 'observe' -or $Mode -eq 'release'){"
    assert export_dispatch in script
    assert observe_dispatch in script
    assert script.index(export_dispatch) < script.index(observe_dispatch)
    export_block = script[script.index(export_dispatch):script.index(observe_dispatch)]
    assert 'Export-PrivateChatSession $ChromePath $SessionBundlePath $StageRoot' in export_block
    assert 'exit 0' in export_block


def test_classify_uses_active_user_without_prompt_or_provider_effect():
    payload = {
        'schemaVersion': 1,
        'kind': 'ordivon.windows-user-browser-classification',
        'standing': 'READY',
        'detail': 'authenticated ChatGPT composer available',
        'providerEffectAttempted': False,
    }
    port = FakePort(payload)
    controller = UserBrowserGatewayController(port, config())
    result = controller.classify()
    assert result['standing'] == 'READY'
    req = port.requests[0]
    assert req.capability == 'execution.windows'
    assert req.context == 'active_user'
    assert '-Mode' in req.args and 'classify' in req.args
    assert '-PromptPath' not in req.args
    assert '-PromptDigest' not in req.args


def test_classify_driver_does_not_require_effect_identity_parameters():
    script = (Path(__file__).resolve().parents[1] / 'scripts' / 'windows_user_browser_chatgpt.ps1').read_text()
    assert '[Parameter(Mandatory=$true)][string]$EffectId' not in script
    assert '[Parameter(Mandatory=$true)][string]$RequestDigest' not in script
    assert "if($Mode -notin @('classify','session-export')" in script
    assert 'EffectId and RequestDigest are required outside classify mode' in script


def test_windows_driver_fails_closed_on_temporary_or_non_durable_compose_routes_before_send():
    script = (Path(__file__).resolve().parents[1] / "scripts" / "windows_user_browser_chatgpt.ps1").read_text()
    assert "function Test-CanonicalChatGptComposeAddress" in script
    assert "return $value -in @('https://chatgpt.com','chatgpt.com')" in script
    assert "function Get-CanonicalChatGptRootNavigationChoice" in script
    assert "$prefix='https://chatgpt.com'" in script
    assert "$name.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)" in script
    assert "$rest[0] -eq [char]0xFF0C" in script
    assert "-like 'https://chatgpt.com*'" not in script
    assert "temporary or non-durable ChatGPT compose route observed before effect" in script
    assert "user-browser:temporary-or-nondurable-compose-route-before-effect" in script
    assert "user-browser:temporary-or-nondurable-compose-route-before-send" in script
    send_fence = script.index("$providerEffectAttempted=$true", script.index("$send=Get-SendControl"))
    assert script.index("$preSendAddress=Get-AddressValue $root") < send_fence
    assert script.index("Test-CanonicalChatGptComposeAddress $preSendAddress") < send_fence
    assert script.index("Emit-Receipt 'pre-effect-failed' $null 'user-browser:temporary-or-nondurable-compose-route-before-send'") < send_fence


def test_windows_driver_canonicalizes_chrome_omnibox_coordinate_and_waits_for_stable_binding():
    script = (Path(__file__).resolve().parents[1] / 'scripts' / 'windows_user_browser_chatgpt.ps1').read_text()
    assert 'function Get-CanonicalChatResource' in script
    assert "(?:https://)?chatgpt\\.com/c/" in script
    assert "if($conversationId.StartsWith('WEB:')){return $null}" in script
    assert "return 'https://chatgpt.com/c/' + $conversationId" in script
    assert '$deadline=(Get-Date).AddSeconds(90)' in script
    assert '$resource=Get-CanonicalChatResource $url' in script


def test_reconcile_classifies_exact_prior_attachment_parameter_binding_failure_as_pre_effect():
    prior = GatewayExecutionResult(
        operation_ref='ordivon-exec:v1:runtime.windows:job-old',
        native_id='job-old', state='failed', exit_code=1,
        artifact_ids=('attempt-old.stdout', 'attempt-old.stderr'), recovery_required=False,
    )
    stderr = (
        r'C:\ProgramData\Ordivon\chat-ingress\windows_user_browser_chatgpt.ps1 : '
        + 'AttachmentManifestPath\n'
        + 'FullyQualifiedErrorId : NamedParameterNotFound,windows_user_browser_chatgpt.ps1\n'
    )
    port = FakePort({}, resolved_result=prior, resolved_stdout='', resolved_stderr=stderr)
    controller = UserBrowserGatewayController(port, config())
    result = controller.reconcile(
        effect_id='effect-attachment', request_digest='sha256:' + '1' * 64,
        prompt_path='/mnt/c/ProgramData/Ordivon/chat-ingress/prompts/p.txt',
        prompt_digest='sha256:' + '3' * 64,
        attachment_manifest_path='/mnt/c/ProgramData/Ordivon/chat-ingress/user-browser/attachment-manifests/m.json',
        attachment_manifest_digest='sha256:' + '4' * 64,
    )
    assert result['standing'] == 'pre-effect-failed'
    assert result['providerEffectAttempted'] is False
    assert result['providerResource'] is None
    assert result['evidenceDigest'].startswith('sha256:')
    assert 'before-driver-entry' in result['detail']
    assert len(port.resolved_requests) == 1
    assert port.resolved_requests[0].request_id.startswith('user-browser:materialize:')
    assert port.requests == []


def test_reconcile_classifies_exact_prior_existing_browser_policy_binding_failure_as_pre_effect():
    prior = GatewayExecutionResult(
        operation_ref='ordivon-exec:v1:runtime.windows:job-old-policy',
        native_id='job-old-policy', state='failed', exit_code=1,
        artifact_ids=('attempt-old.stdout', 'attempt-old.stderr'), recovery_required=False,
    )
    stderr = (
        r'C:\\ProgramData\\Ordivon\\chat-ingress\\windows_user_browser_chatgpt.ps1 : '
        + 'ExistingBrowserPolicy\n'
        + 'FullyQualifiedErrorId : NamedParameterNotFound,windows_user_browser_chatgpt.ps1\n'
    )
    port = FakePort({}, resolved_result=prior, resolved_stdout='', resolved_stderr=stderr)
    controller = UserBrowserGatewayController(port, config())
    result = controller.reconcile(
        effect_id='effect-policy', request_digest='sha256:' + '1' * 64,
        prompt_path='/mnt/c/ProgramData/Ordivon/chat-ingress/prompts/p.txt',
        prompt_digest='sha256:' + '3' * 64,
        attachment_manifest_path='/mnt/c/ProgramData/Ordivon/chat-ingress/user-browser/attachment-manifests/m.json',
        attachment_manifest_digest='sha256:' + '4' * 64,
        attempt_generation=2,
    )
    assert result['standing'] == 'pre-effect-failed'
    assert result['providerEffectAttempted'] is False
    assert result['providerResource'] is None
    assert 'existing-browser-policy' in result['detail']
    assert len(port.resolved_requests) == 1
    assert port.requests == []


def test_reconcile_does_not_downgrade_unrecognized_failed_execution_to_pre_effect():
    prior = GatewayExecutionResult(
        operation_ref='ordivon-exec:v1:runtime.windows:job-old',
        native_id='job-old', state='failed', exit_code=1,
        artifact_ids=('attempt-old.stdout', 'attempt-old.stderr'), recovery_required=False,
    )
    payload = {
        'schemaVersion': 1, 'kind': 'ordivon.windows-user-browser-attempt',
        'effectId': 'effect-attachment', 'standing': 'unknown',
        'providerResource': None, 'evidenceDigest': 'sha256:' + '5' * 64,
        'detail': 'reconcile-no-binding', 'providerEffectAttempted': True,
    }
    port = FakePort(
        payload, resolved_result=prior, resolved_stdout='',
        resolved_stderr='some unrelated process failure',
    )
    controller = UserBrowserGatewayController(port, config())
    result = controller.reconcile(
        effect_id='effect-attachment', request_digest='sha256:' + '1' * 64,
        prompt_path='/mnt/c/ProgramData/Ordivon/chat-ingress/prompts/p.txt',
        prompt_digest='sha256:' + '3' * 64,
        attachment_manifest_path='/mnt/c/ProgramData/Ordivon/chat-ingress/user-browser/attachment-manifests/m.json',
        attachment_manifest_digest='sha256:' + '4' * 64,
    )
    assert result['standing'] == 'unknown'
    assert len(port.resolved_requests) == 1
    assert len(port.requests) == 1
    assert 'reconcile' in port.requests[0].args


def test_reconcile_recovers_successful_prior_materialize_pre_effect_receipt_without_execute():
    prior = GatewayExecutionResult(
        operation_ref='ordivon-exec:v1:runtime.windows:job-prior',
        native_id='job-prior', state='succeeded', exit_code=0,
        artifact_ids=('attempt-prior.stdout',), recovery_required=False,
    )
    receipt = {
        'schemaVersion': 1,
        'kind': 'ordivon.windows-user-browser-attempt',
        'effectId': 'effect-prior',
        'standing': 'pre-effect-failed',
        'providerResource': None,
        'evidenceDigest': 'sha256:' + '6' * 64,
        'detail': 'user-browser:composer-unavailable',
        'providerEffectAttempted': False,
    }
    port = FakePort(
        {}, resolved_result=prior, resolved_stdout=json.dumps(receipt) + '\n'
    )
    controller = UserBrowserGatewayController(port, config())
    result = controller.reconcile(
        effect_id='effect-prior', request_digest='sha256:' + '1' * 64,
        prompt_path='/mnt/c/ProgramData/Ordivon/chat-ingress/prompts/p.txt',
        prompt_digest='sha256:' + '3' * 64,
        attachment_manifest_path='/mnt/c/ProgramData/Ordivon/chat-ingress/user-browser/attachment-manifests/m.json',
        attachment_manifest_digest='sha256:' + '4' * 64,
        attempt_generation=4,
    )
    assert result == receipt
    assert len(port.resolved_requests) == 1
    assert port.resolved_requests[0].request_id.startswith('user-browser:materialize:')
    assert 'reconcile' not in port.resolved_requests[0].args
    assert port.requests == []


def test_reconcile_recovers_successful_prior_materialize_bound_receipt_without_execute():
    prior = GatewayExecutionResult(
        operation_ref='ordivon-exec:v1:runtime.windows:job-bound',
        native_id='job-bound', state='succeeded', exit_code=0,
        artifact_ids=('attempt-bound.stdout',), recovery_required=False,
    )
    receipt = {
        'schemaVersion': 1,
        'kind': 'ordivon.windows-user-browser-attempt',
        'effectId': 'effect-bound',
        'standing': 'bound',
        'providerResource': 'https://chatgpt.com/c/exact-bound-conversation',
        'evidenceDigest': 'sha256:' + '7' * 64,
        'detail': 'provider-bound',
        'providerEffectAttempted': True,
    }
    port = FakePort(
        {}, resolved_result=prior, resolved_stdout=json.dumps(receipt) + '\n'
    )
    controller = UserBrowserGatewayController(port, config())
    result = controller.reconcile(
        effect_id='effect-bound', request_digest='sha256:' + '1' * 64,
        prompt_path='/mnt/c/ProgramData/Ordivon/chat-ingress/prompts/p.txt',
        prompt_digest='sha256:' + '3' * 64,
        attachment_manifest_path='/mnt/c/ProgramData/Ordivon/chat-ingress/user-browser/attachment-manifests/m.json',
        attachment_manifest_digest='sha256:' + '4' * 64,
        attempt_generation=4,
    )
    assert result == receipt
    assert result['providerResource'] == 'https://chatgpt.com/c/exact-bound-conversation'
    assert len(port.resolved_requests) == 1
    assert port.requests == []


def test_windows_driver_has_structural_chatgpt_readiness_and_localization_independent_fallbacks():
    script = (Path(__file__).resolve().parents[1] / 'scripts' / 'windows_user_browser_chatgpt.ps1').read_text()
    assert 'function Get-Composer' in script
    assert "Get-EditById $Root 'prompt-textarea'" in script  # legacy fast path only
    assert "Get-EditById $Root 'RootWebArea'" in script
    assert '[System.Windows.Automation.ControlType]::Edit' in script
    assert 'TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern' in script
    assert 'if($usable.Count -eq 1){return $usable[0]}' in script
    assert 'function Wait-ForChatGptPage' in script
    assert "Start-Sleep -Milliseconds 750" in script
    assert 'ERR_PROXY_CONNECTION_FAILED' in script
    assert "Standing='NETWORK_UNAVAILABLE'" in script
    assert 'function Test-AccountChooser' in script
    assert "Standing='AUTH_REQUIRED'" in script
    assert 'account selection required' in script
    assert "@[A-Z0-9.-]+\\.[A-Z]{2,}" in script
    # Authentication/account-selection surfaces are detected but never activated by the driver.
    assert 'Test-AccountChooser $Root).Invoke' not in script
    assert 'function Get-SendControl' in script
    assert 'function Get-UploadControl' in script
    assert "Get-EditById $window '1148'" in script
    assert "Get-EditById $window '1'" in script
    # Provider-side challenge handling stays fail-closed and is never activated.
    assert "Standing='CHALLENGE_GATED'" in script
    assert 'verify you are human".invoke' not in script.lower()


def test_windows_user_browser_composer_text_injection_reacquires_dynamic_element():
    script = (Path(__file__).resolve().parents[1] / "scripts" / "windows_user_browser_chatgpt.ps1").read_text()
    assert "function Set-ComposerTextFresh" in script
    assert "for($attempt=1;$attempt -le $MaxAttempts;$attempt++)" in script
    assert "$root=Get-Root $Browser" in script
    assert "$element=Get-Composer $root" in script
    assert "ValuePattern]::Pattern" in script
    assert "readback-mismatch" in script
    assert "$composer=Set-ComposerTextFresh $browser $prompt 'composer prompt'" in script
    assert "$null=Set-ComposerTextFresh $browser '' 'composer clear'" in script
    assert "OrdivonUnicodeInput" not in script
    helper = script.split("function Set-ComposerTextFresh", 1)[1].split("function Test-AccountChooser", 1)[0]
    assert "LegacyIAccessiblePattern" not in helper
    assert "SendKeys" not in helper
    assert "Clipboard" not in helper


def test_session_export_controller_projects_only_sanitized_receipt():
    payload = {
        'schemaVersion': 1,
        'kind': 'ordivon.windows-user-browser-session-export',
        'standing': 'EXPORTED',
        'bundleDigest': 'sha256:' + '4' * 64,
        'cookieCount': 7,
        'detailCode': 'ok',
        'rawCredentialProjected': False,
        'providerEffectAttempted': False,
        'sendAttempted': False,
    }
    port = FakePort(payload)
    controller = UserBrowserGatewayController(port, config())
    result = controller.export_session_state(
        bundle_path='/mnt/c/ProgramData/Ordivon/chat-ingress/session-continuity/probe.json',
        export_id='export-1',
    )
    assert result['standing'] == 'EXPORTED'
    assert result['cookieCount'] == 7
    req = port.requests[0]
    assert req.context == 'active_user'
    assert '-Mode' in req.args and 'session-export' in req.args
    assert '-SessionBundlePath' in req.args
    assert req.args[req.args.index('-SessionBundlePath') + 1] == r'C:\ProgramData\Ordivon\chat-ingress\session-continuity\probe.json'


def test_session_export_rejects_undeclared_payload_fields():
    raw = json.dumps({
        'schemaVersion': 1,
        'kind': 'ordivon.windows-user-browser-session-export',
        'standing': 'EXPORTED',
        'bundleDigest': 'sha256:' + '4' * 64,
        'cookieCount': 1,
        'detailCode': 'ok',
        'rawCredentialProjected': False,
        'providerEffectAttempted': False,
        'sendAttempted': False,
        'cookies': [{'name': 'must-never-cross'}],
    })
    with pytest.raises(RuntimeError, match='undeclared fields'):
        UserBrowserGatewayController._parse_session_export(raw)


def test_windows_user_browser_new_window_policy_reuses_existing_chrome_without_process_takeover():
    script = (Path(__file__).resolve().parents[1] / "scripts" / "windows_user_browser_chatgpt.ps1").read_text()
    assert "[ValidateSet('refuse','new-window')][string]$ExistingBrowserPolicy='new-window'" in script
    assert "$existing.Count -gt 0 -and $ExistingBrowserPolicy -eq 'refuse'" in script
    assert "carrier-will-not-take-over-existing-browser" not in script
    assert "host-policy-refuses-shared-profile-window" in script
    assert "'--new-window'" in script


def test_windows_user_browser_release_closes_exact_window_without_killing_shared_chrome_processes():
    script = (Path(__file__).resolve().parents[1] / "scripts" / "windows_user_browser_chatgpt.ps1").read_text()
    release_block = script.split("if($Mode -eq 'observe' -or $Mode -eq 'release'){", 1)[1].split(
        "\n}\n\nif(-not (Test-Path -LiteralPath $ChromePath -PathType Leaf)){", 1
    )[0]
    assert "Find-BrowserForResource $TargetResource" in release_block
    assert "Close-ExactBrowserWindow $browser" in release_block
    assert "Stop-Process" not in release_block
    assert "without terminating shared Chrome processes" in release_block


def test_user_browser_gateway_passes_explicit_existing_browser_policy():
    cfg = config()
    assert cfg.existing_browser_policy == 'new-window'
    controller = UserBrowserGatewayController(FakePort({
        'schemaVersion': 1,
        'kind': 'ordivon.windows-user-browser-classification',
        'standing': 'READY',
        'detail': 'ready',
        'providerEffectAttempted': False,
    }), UserBrowserGatewayConfig(
        workspace_id=cfg.workspace_id,
        powershell_path=cfg.powershell_path,
        driver_path=cfg.driver_path,
        proxy_url=cfg.proxy_url,
        linux_stage_root=cfg.linux_stage_root,
        windows_stage_root=cfg.windows_stage_root,
        existing_browser_policy='new-window',
    ))
    result = controller.classify()
    assert result['standing'] == 'READY'
    req = controller.port.requests[0]
    assert '-ExistingBrowserPolicy' in req.args
    idx = req.args.index('-ExistingBrowserPolicy')
    assert req.args[idx + 1] == 'new-window'


def test_windows_user_browser_three_chrome_launches_share_scoped_network_fence():
    source = (Path(__file__).resolve().parents[1] / "scripts" /
              "windows_user_browser_chatgpt.ps1").read_text()
    launches = re.findall(
        r"\$args=@\((.*?)\)\s*(?:\$browser=)?Start-Process -FilePath "
        r"\$(?:ChromePath|ChromeExecutable)",
        source,
        flags=re.DOTALL,
    )
    assert len(launches) == 3
    for args in launches:
        assert "'--disable-quic'" in args
        assert "('--proxy-server='+$ProxyUrl)" in args
        assert "'--proxy-bypass-list=<-loopback>'" in args
        assert "'--force-webrtc-ip-handling-policy=disable_non_proxied_udp'" in args



def test_existing_chrome_new_window_must_fence_real_root_process_flags():
    script = (Path(__file__).resolve().parents[1] / "scripts" /
              "windows_user_browser_chatgpt.ps1").read_text()
    assert "function Test-WholeChromeArg" in script
    assert "function Test-ExistingChromeNetworkFence" in script
    assert "Get-CimInstance Win32_Process" in script
    assert "('--proxy-server='+$ProxyUrl)" in script
    assert "'--proxy-bypass-list=<-loopback>'" in script
    assert "'--force-webrtc-ip-handling-policy=disable_non_proxied_udp'" in script
    assert script.count(
        "$ExistingBrowserPolicy -eq 'new-window' -and "
        "-not (Test-ExistingChromeNetworkFence $ProxyUrl)"
    ) == 2
    assert "user-browser:existing-chrome-network-fence-unverified" in script
    assert "existing Chrome network fence unverified" in script
    for mode in ("classify", "materialize"):
        part = (
            script.split("if($Mode -eq 'classify'){", 1)[1]
            if mode == "classify"
            else script.rsplit("$existing=@(Get-Process chrome -ErrorAction SilentlyContinue)", 1)[1]
        )
        gate = part.find("Test-ExistingChromeNetworkFence $ProxyUrl")
        started = part.find("Start-Process -FilePath $ChromePath")
        assert 0 <= gate < started



def test_whole_chrome_arg_regex_has_exact_powershell_escapes():
    script = (Path(__file__).resolve().parents[1] / "scripts" /
              "windows_user_browser_chatgpt.ps1").read_text()
    slash = chr(92)
    assert "(?<!" + slash + "S)" in script
    assert "(?!" + slash + "S)" in script
    assert "(?<!" + slash * 2 + "S)" not in script
    assert "(?!" + slash * 2 + "S)" not in script
    assert "('--proxy-server='+$ExpectedProxy)" in script


def test_windows_user_browser_observe_uses_first_party_api_with_rendered_turn_fallback_not_custom_markers():
    script = (Path(__file__).resolve().parents[1] / "scripts" / "windows_user_browser_chatgpt.ps1").read_text()
    assert "function Get-FirstPartyTurnObservation" in script
    assert "/backend-api/conversation/" in script
    observe_block = script.split("if($Mode -eq 'observe'){", 1)[1].split(
        "Close-ExactBrowserWindow $browser", 1
    )[0]
    assert "Get-FirstPartyTurnObservation" in observe_block
    assert "OutputBeginMarker" not in observe_block
    assert "OutputEndMarker" not in observe_block
    observer = script.split("function Get-FirstPartyTurnObservation", 1)[1].split(
        "\nfunction ", 1
    )[0]
    assert "data-content-search-turn-key" in observer
    assert "data-content-search-unit-key" in observer
    assert "data-talvt-turn-state" in observer
    assert 'return observeDom("conversation-read-http-" + response.status)' in observer


def test_windows_user_browser_requires_first_party_observer_before_send():
    script = (Path(__file__).resolve().parents[1] / "scripts" / "windows_user_browser_chatgpt.ps1").read_text()
    send = "$providerEffectAttempted=$true"
    gate = "$observerGate=Ensure-FirstPartyTurnObserverReadyBeforeSend"
    assert gate in script
    assert script.index(gate, script.index("$page=Wait-ForChatGptPage")) < script.index(send)
    pre_send = script[script.index(gate):script.index(send)]
    assert "HUMAN_APPROVAL_REQUIRED" in pre_send
    assert "Emit-Receipt 'human-required'" in pre_send
    assert "Emit-Receipt 'pre-effect-failed'" in pre_send


def test_windows_user_browser_first_party_observer_handles_exact_identity_terminal_and_active_branch():
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed to evaluate the embedded first-party observer")
    source = (Path(__file__).resolve().parents[1] / "scripts" / "windows_user_browser_chatgpt.ps1").read_text()
    expression = source.split('$expression=@"', 1)[1].split('\n"@', 1)[0].strip()
    expression = expression.replace("$cidJson", json.dumps("conversation-1"))
    expression = expression.replace("$effectMarkerJson", json.dumps("EFFECT_ID=effect-1"))

    def message(role, part, *, end_turn=None, status=None, time=0):
        return {
            "author": {"role": role},
            "content": {"parts": [part]},
            "end_turn": end_turn,
            "status": status,
            "create_time": time,
        }

    cases = [
        {
            "name": "prefix-must-not-bind",
            "mapping": {
                "u": {"parent": None, "message": message("user", "EFFECT_ID=effect-1-extra")},
                "a": {"parent": "u", "message": message("assistant", "wrong", end_turn=True, status="finished_successfully")},
            },
            "expected": "EXPECTED_USER_TURN_NOT_VISIBLE",
        },
        {
            "name": "nonterminal-must-not-capture",
            "mapping": {
                "u": {"parent": None, "message": message("user", "EFFECT_ID=effect-1")},
                "a": {"parent": "u", "message": message("assistant", "partial", end_turn=False, status="finished_successfully")},
            },
            "expected": "ASSISTANT_OUTPUT_NOT_COMPLETE",
        },
        {
            "name": "inactive-regenerated-branch-must-not-win",
            "current_node": "a_active",
            "mapping": {
                "u": {"parent": None, "message": message("user", "EFFECT_ID=effect-1")},
                "a_old": {"parent": "u", "message": message("assistant", "old final", end_turn=True, status="finished_successfully", time=99)},
                "a_active": {"parent": "u", "message": message("assistant", "pending", end_turn=False, status="in_progress", time=1)},
            },
            "expected": "ASSISTANT_OUTPUT_NOT_COMPLETE",
        },
        {
            "name": "exact-terminal-active-assistant-captures",
            "current_node": "a",
            "mapping": {
                "u": {"parent": None, "message": message("user", "EFFECT_ID=effect-1")},
                "a": {"parent": "u", "message": message("assistant", "complete", end_turn=True, status="finished_successfully")},
            },
            "expected": "CAPTURED",
        },
    ]
    runner = """
const expression = %s;
const cases = %s;
(async () => {
  const results = [];
  for (const c of cases) {
    global.fetch = async () => ({ok: true, json: async () => ({mapping: c.mapping, current_node: c.current_node})});
    const result = await eval(expression);
    results.push({name: c.name, actual: result.standing, expected: c.expected});
  }
  console.log(JSON.stringify(results));
})().catch(error => {console.error(String(error));process.exit(1)});
""" % (json.dumps(expression), json.dumps(cases))
    completed = subprocess.run([node], input=runner, text=True, capture_output=True, timeout=20)
    assert completed.returncode == 0, completed.stderr
    rows = json.loads(completed.stdout)
    assert [row for row in rows if row["actual"] != row["expected"]] == []


def test_windows_user_browser_observer_supports_websocket_only_devtools_and_bounded_consent():
    script = (Path(__file__).resolve().parents[1] / "scripts" / "windows_user_browser_chatgpt.ps1").read_text()
    assert "function Get-DevToolsBrowserEndpoint" in script
    assert "function Get-DevToolsPageTargets" in script
    assert "'Target.getTargets'" in script
    assert "'Target.attachToTarget'" in script
    assert "browserWebSocketUrl" in script
    assert "SetRequestHeader('Origin','http://localhost')" in script
    assert "function New-CdpCancellation" in script
    assert ".CancelAfter(" in script


def test_output_parser_accepts_first_party_observer_hold():
    payload = {
        "schemaVersion": 1,
        "kind": "ordivon.windows-user-browser-output-observation",
        "effectId": "effect-1",
        "targetResource": "https://chatgpt.com/c/abcdefghi",
        "observedResource": "https://chatgpt.com/c/abcdefghi",
        "standing": "FIRST_PARTY_OBSERVER_UNAVAILABLE",
        "detail": "permission not yet granted",
        "expectedPromptDigest": "sha256:" + "1" * 64,
        "assistantOutput": None,
        "assistantOutputDigest": None,
        "evidenceDigest": "sha256:" + "2" * 64,
        "providerEffectAttempted": False,
        "composerFilled": False,
        "sendAttempted": False,
    }
    parsed = UserBrowserGatewayController._parse_output_observation(
        json.dumps(payload),
        effect_id="effect-1",
        target_resource="https://chatgpt.com/c/abcdefghi",
    )
    assert parsed["standing"] == "FIRST_PARTY_OBSERVER_UNAVAILABLE"


def test_windows_user_browser_first_party_observer_reuses_persistent_browser_harness_daemon():
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "windows_user_browser_chatgpt.ps1"
    ).read_text()
    assert "function Get-PersistentBrowserHarnessBinding" in script
    assert "function Invoke-PersistentBrowserHarnessEvaluation" in script
    assert "Ordivon-RealChrome-BrowserHarness" in script
    assert "SetEnvironmentVariable('BH_REQUIRE_EXISTING_DAEMON','1','Process')" in script
    assert "browser-harness.exe" in script

    availability = script.split(
        "function Test-FirstPartyTurnObserverAvailable", 1
    )[1].split("\nfunction ", 1)[0]
    assert "Test-PersistentBrowserHarnessReady" in availability
    assert "Get-DevToolsPageTargets" not in availability

    observer = script.split("function Get-FirstPartyTurnObservation", 1)[1].split(
        "\nfunction ", 1
    )[0]
    assert "Invoke-PersistentBrowserHarnessEvaluation" in observer
    assert "Get-FirstPartyDevToolsTargets" not in observer


def test_windows_user_browser_persistent_binding_is_fail_closed_and_never_starts_replacement_client():
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "windows_user_browser_chatgpt.ps1"
    ).read_text()
    binding = script.split("function Get-PersistentBrowserHarnessBinding", 1)[1].split(
        "\nfunction ", 1
    )[0]
    assert "Get-ScheduledTask" in binding
    assert "$PersistentBrowserHarnessTaskName" in binding
    assert "Interactive" in binding
    assert "Limited" in binding
    assert "Running" in binding
    assert "Start-ScheduledTask" not in binding
    assert "Register-ScheduledTask" not in binding

    environment = script.split(
        "function Invoke-WithPersistentBrowserHarnessEnvironment", 1
    )[1].split("\nfunction ", 1)[0]
    assert "BH_REQUIRE_EXISTING_DAEMON" in environment
    assert "SetEnvironmentVariable('BH_REQUIRE_EXISTING_DAEMON','1','Process')" in environment

    evaluate = script.split("function Invoke-PersistentBrowserHarnessEvaluation", 1)[1].split(
        "\nfunction ", 1
    )[0]
    assert "Invoke-WithPersistentBrowserHarnessEnvironment" in evaluate
    assert "BU_CDP_WS" not in evaluate
    assert "BU_CDP_URL" not in evaluate
    assert "ClientWebSocket" not in evaluate


def test_windows_user_browser_object_lists_are_materialized_with_toarray_for_windows_powershell_51():
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "windows_user_browser_chatgpt.ps1"
    ).read_text()
    for function_name, variable in (
        ("Find-BrowserForResource", "matches"),
        ("Get-DevToolsPageTargets", "targets"),
        ("Get-FirstPartyDevToolsTargets", "matches"),
    ):
        block = script.split("function " + function_name, 1)[1].split("\nfunction ", 1)[0]
        assert "return $" + variable + ".ToArray()" in block
        assert "return @($" + variable + ")" not in block

def test_windows_user_browser_first_party_observer_falls_back_to_rendered_turn_dom_when_api_unavailable():
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed to evaluate the embedded first-party observer")
    source = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "windows_user_browser_chatgpt.ps1"
    ).read_text()
    expression = source.split('$expression=@"', 1)[1].split('\n"@', 1)[0].strip()
    expression = expression.replace("$cidJson", json.dumps("conversation-1"))
    expression = expression.replace("$effectMarkerJson", json.dumps("EFFECT_ID=effect-1"))

    cases = [
        {
            "name": "exact-complete-dom-turn-captures",
            "turns": [
                {
                    "key": "fallback-turn-1",
                    "state": "complete",
                    "units": [
                        {"key": "fallback-turn-1:0:user", "text": "hello\nEFFECT_ID=effect-1"},
                        {"key": "fallback-turn-1:2:assistant", "text": "done"},
                    ],
                }
            ],
            "expected": "CAPTURED",
        },
        {
            "name": "prefix-must-not-bind-in-dom",
            "turns": [
                {
                    "key": "fallback-turn-1",
                    "state": "complete",
                    "units": [
                        {"key": "fallback-turn-1:0:user", "text": "EFFECT_ID=effect-1-extra"},
                        {"key": "fallback-turn-1:2:assistant", "text": "wrong"},
                    ],
                }
            ],
            "expected": "EXPECTED_USER_TURN_NOT_VISIBLE",
        },
        {
            "name": "user-only-dom-turn-is-not-complete",
            "turns": [
                {
                    "key": "fallback-turn-1",
                    "state": "complete",
                    "units": [
                        {"key": "fallback-turn-1:0:user", "text": "EFFECT_ID=effect-1"},
                    ],
                }
            ],
            "expected": "ASSISTANT_OUTPUT_NOT_COMPLETE",
        },
        {
            "name": "noncomplete-state-does-not-capture",
            "turns": [
                {
                    "key": "fallback-turn-1",
                    "state": "streaming",
                    "units": [
                        {"key": "fallback-turn-1:0:user", "text": "EFFECT_ID=effect-1"},
                        {"key": "fallback-turn-1:2:assistant", "text": "partial"},
                    ],
                }
            ],
            "expected": "ASSISTANT_OUTPUT_NOT_COMPLETE",
        },
    ]
    runner = """
const expression = %s;
const cases = %s;

function makeUnit(row) {
  return {
    innerText: row.text,
    textContent: row.text,
    getAttribute(name) {
      if (name === 'data-content-search-unit-key') return row.key;
      if (name === 'data-chatgpt-search-message-ids') return null;
      return null;
    },
    querySelector(selector) {
      if (selector === '[data-markdown-text-style="assistant-message"]' && row.key.endsWith(':assistant')) {
        return {innerText: row.text, textContent: row.text};
      }
      return null;
    },
  };
}

function makeTurn(row) {
  const units = row.units.map(makeUnit);
  return {
    getAttribute(name) {
      if (name === 'data-content-search-turn-key') return row.key;
      if (name === 'data-talvt-turn-state') return row.state;
      return null;
    },
    querySelectorAll(selector) {
      if (selector === '[data-content-search-unit-key]') return units;
      return [];
    },
    querySelector() { return null; },
    closest() { return null; },
  };
}

(async () => {
  const results = [];
  for (const c of cases) {
    global.fetch = async () => ({ok: false, status: 404});
    global.document = {
      querySelectorAll(selector) {
        if (selector === '[data-content-search-turn-key]') return c.turns.map(makeTurn);
        return [];
      },
    };
    const result = await eval(expression);
    results.push({
      name: c.name,
      actual: result.standing,
      expected: c.expected,
      detail: result.detail,
      output: result.assistantOutput,
    });
  }
  console.log(JSON.stringify(results));
})().catch(error => {console.error(String(error));process.exit(1)});
""" % (json.dumps(expression), json.dumps(cases))
    completed = subprocess.run(
        [node], input=runner, text=True, capture_output=True, timeout=20
    )
    assert completed.returncode == 0, completed.stderr
    rows = json.loads(completed.stdout)
    assert [row for row in rows if row["actual"] != row["expected"]] == []
    captured = next(row for row in rows if row["name"] == "exact-complete-dom-turn-captures")
    assert captured["output"] == "done"

def test_windows_user_browser_first_party_observer_declares_current_dom_turn_contract():
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "windows_user_browser_chatgpt.ps1"
    ).read_text()
    assert "data-content-search-turn-key" in script
    assert "data-content-search-unit-key" in script
    assert "data-talvt-turn-state" in script
    assert 'data-markdown-text-style="assistant-message"' in script


def test_windows_user_browser_presend_gate_starts_one_installed_stopped_persistent_client_without_postsend_rebind():
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "windows_user_browser_chatgpt.ps1"
    ).read_text()
    assert "function Ensure-FirstPartyTurnObserverReadyBeforeSend" in script
    ensure = script.split(
        "function Ensure-FirstPartyTurnObserverReadyBeforeSend", 1
    )[1].split("\nfunction ", 1)[0]
    assert "Get-PersistentBrowserHarnessBinding $false" in ensure
    assert "Invoke-PersistentBrowserHarnessCarrier" in ensure
    assert "'start'" in ensure
    assert "HUMAN_APPROVAL_REQUIRED" in ensure
    assert "Register-ScheduledTask" not in ensure
    assert "Stop-ScheduledTask" not in ensure
    assert "Unregister-ScheduledTask" not in ensure

    send = "$providerEffectAttempted=$true"
    call = "$observerGate=Ensure-FirstPartyTurnObserverReadyBeforeSend"
    assert script.count("Ensure-FirstPartyTurnObserverReadyBeforeSend") == 2
    assert script.index(call) < script.index(send)
    gate = script[script.index(call):script.index(send)]
    assert "'HUMAN_APPROVAL_REQUIRED'" in gate
    assert "Emit-Receipt 'human-required'" in gate

    observe_release = script.split("if($Mode -eq 'observe' -or $Mode -eq 'release'){", 1)[1].split(
        "if(-not (Test-Path -LiteralPath $ChromePath", 1
    )[0]
    assert "Ensure-FirstPartyTurnObserverReadyBeforeSend" not in observe_release


def test_windows_user_browser_persistent_binding_requires_current_interactive_user_and_exact_harness_version():
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "windows_user_browser_chatgpt.ps1"
    ).read_text()
    binding = script.split("function Get-PersistentBrowserHarnessBinding", 1)[1].split(
        "\nfunction ", 1
    )[0]
    assert "Get-CimInstance Win32_ComputerSystem" in binding
    assert "Principal.UserId" in binding
    assert "System.Security.Principal.NTAccount" in binding
    assert "System.Security.Principal.SecurityIdentifier" in binding
    assert ".Translate(" in binding
    assert "$PersistentBrowserHarnessExpectedVersion='0.1.13'" in script
    ready = script.split("function Test-PersistentBrowserHarnessReady", 1)[1].split(
        "\nfunction ", 1
    )[0]
    assert "$PersistentBrowserHarnessExpectedVersion" in ready
    assert ".version" in ready


def test_existing_chrome_is_reused_by_default_through_mature_new_window_policy():
    root = Path(__file__).resolve().parents[1]
    carrier_source = (root / "scripts" / "agent_automation_browserless.py").read_text()
    deploy_source = (root / "scripts" / "agent_automation_mcp_deploy.py").read_text()
    gateway_source = (root / "src" / "ordivon_harness" / "user_browser_gateway.py").read_text()

    script = (Path(__file__).resolve().parents[1] / "scripts" / "windows_user_browser_chatgpt.ps1").read_text()
    assert config().existing_browser_policy == "new-window"
    assert 'existing_browser_policy: str = "new-window"' in carrier_source
    assert 'value.get("existingBrowserPolicy", "new-window")' in carrier_source
    assert 'existing_browser_policy: str = \'new-window\'' in gateway_source
    assert 'user_browser.get("existing_browser_policy", "new-window")' in deploy_source
    assert "[ValidateSet('refuse','new-window')][string]$ExistingBrowserPolicy='new-window'" in script
    # A matching existing real Chrome process must retain the configured proxy fence.
    assert "$ExistingBrowserPolicy -eq 'new-window' -and -not (Test-ExistingChromeNetworkFence $ProxyUrl)" in script
    # The strict policy remains available when a caller explicitly selects it.
    assert "$ExistingBrowserPolicy -eq 'refuse'" in script
