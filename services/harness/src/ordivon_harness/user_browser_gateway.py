from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from .gateway_execution_port import GatewayExecutionPort, GatewayExecutionRequest


def _digest_text(value: str) -> str:
    return 'sha256:' + hashlib.sha256(value.encode('utf-8')).hexdigest()


@dataclass(frozen=True, slots=True)
class UserBrowserGatewayConfig:
    workspace_id: str
    powershell_path: str
    driver_path: str
    proxy_url: str
    linux_stage_root: str
    windows_stage_root: str
    existing_browser_policy: str = 'refuse'
    timeout_ms: int = 150_000

    def __post_init__(self) -> None:
        for value, label in (
            (self.workspace_id, 'workspace id'),
            (self.powershell_path, 'PowerShell path'),
            (self.driver_path, 'driver path'),
            (self.proxy_url, 'proxy URL'),
            (self.linux_stage_root, 'Linux stage root'),
            (self.windows_stage_root, 'Windows stage root'),
        ):
            if not value or value != value.strip():
                raise ValueError(f'UserBrowser {label} must be non-empty and trimmed')
        if not self.proxy_url.startswith('http://127.0.0.1:'):
            raise ValueError('UserBrowser proxy must remain loopback HTTP')
        if self.existing_browser_policy not in {'refuse', 'new-window'}:
            raise ValueError("UserBrowser existing browser policy must be 'refuse' or 'new-window'")
        if type(self.timeout_ms) is not int or not 1 <= self.timeout_ms <= 900_000:
            raise ValueError('UserBrowser timeout must be between 1 and 900000 ms')

    def windows_prompt_path(self, prompt_path: str) -> str:
        from pathlib import Path

        root = Path(self.linux_stage_root).resolve(strict=False)
        candidate = Path(prompt_path).resolve(strict=False)
        try:
            relative = candidate.relative_to(root)
        except ValueError as error:
            raise ValueError('UserBrowser prompt path is outside the configured staging root') from error
        suffix = '\\'.join(relative.parts)
        return self.windows_stage_root.rstrip('\\/') + ('\\' + suffix if suffix else '')


class UserBrowserGatewayController:
    def __init__(self, port: GatewayExecutionPort, config: UserBrowserGatewayConfig) -> None:
        self.port = port
        self.config = config

    @staticmethod
    def _request_id(
        mode: str,
        effect_id: str,
        request_digest: str,
        prompt_digest: str,
        attachment_manifest_digest: str | None = None,
        attempt_generation: int = 1,
    ) -> str:
        if type(attempt_generation) is not int or attempt_generation < 1:
            raise ValueError('UserBrowser attempt generation must be a positive integer')
        parts = [mode, effect_id, request_digest, prompt_digest]
        if attachment_manifest_digest is not None:
            parts.append(attachment_manifest_digest)
        if attempt_generation > 1:
            parts.append(f'attempt-generation={attempt_generation}')
        suffix = _digest_text('|'.join(parts))[7:39]
        return f'user-browser:{mode}:{suffix}'

    @staticmethod
    def _parse_payload(raw: str, *, effect_id: str) -> dict:
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines:
            raise RuntimeError('Windows user-browser execution returned no JSON receipt')
        try:
            payload = json.loads(lines[-1])
        except json.JSONDecodeError as error:
            raise RuntimeError('Windows user-browser execution returned invalid JSON') from error
        if not isinstance(payload, dict):
            raise RuntimeError('Windows user-browser receipt must be an object')
        if payload.get('kind') != 'ordivon.windows-user-browser-attempt':
            raise RuntimeError('Windows user-browser receipt kind is invalid')
        if payload.get('effectId') != effect_id:
            raise RuntimeError('Windows user-browser effect identity mismatch')
        if payload.get('schemaVersion') != 1:
            raise RuntimeError('Windows user-browser receipt schema is invalid')
        standing = payload.get('standing')
        if standing not in {
            'bound', 'submit-observed', 'pre-effect-failed', 'human-required', 'unknown'
        }:
            raise RuntimeError('Windows user-browser standing is invalid')
        attempted = payload.get('providerEffectAttempted')
        if not isinstance(attempted, bool):
            raise RuntimeError('Windows user-browser receipt omitted providerEffectAttempted')
        evidence = payload.get('evidenceDigest')
        if not isinstance(evidence, str) or not evidence.startswith('sha256:') or len(evidence) != 71:
            raise RuntimeError('Windows user-browser evidence digest is invalid')
        detail = payload.get('detail')
        if not isinstance(detail, str) or not detail or detail != detail.strip():
            raise RuntimeError('Windows user-browser detail is invalid')
        resource = payload.get('providerResource')
        if standing == 'bound':
            if not attempted or not isinstance(resource, str) or not resource.startswith('https://chatgpt.com/c/'):
                raise RuntimeError('Windows user-browser BOUND receipt is incomplete')
        elif resource is not None:
            raise RuntimeError('Only BOUND user-browser receipt may expose providerResource')
        if standing in {'pre-effect-failed', 'human-required'} and attempted:
            raise RuntimeError('Pre-effect user-browser receipt cannot report SEND attempted')
        return payload

    def _active_user_admission(self) -> tuple[bool, str, str, tuple[str, ...]]:
        try:
            standing = self.port.capability_standing('execution.windows')
        except Exception:
            detail = 'execution.windows capability projection unavailable; active_user effect held'
            evidence = _digest_text(
                json.dumps(
                    {
                        'capability': 'execution.windows',
                        'requiredContext': 'active_user',
                        'standing': 'PROJECTION_UNAVAILABLE',
                    },
                    sort_keys=True,
                    separators=(',', ':'),
                )
            )
            return False, evidence, detail, ()
        if standing.supports_context('active_user'):
            return True, standing.projection_digest, 'active_user available', standing.contexts
        detail = 'execution.windows active_user context unavailable; provider effect held pre-effect'
        evidence = _digest_text(
            json.dumps(
                {
                    'available': standing.available,
                    'capability': standing.capability,
                    'configured': standing.configured,
                    'contexts': list(standing.contexts),
                    'projectionDigest': standing.projection_digest,
                    'requiredContext': 'active_user',
                },
                sort_keys=True,
                separators=(',', ':'),
            )
        )
        return False, evidence, detail, standing.contexts

    def _execution_request(
        self,
        mode: str,
        *,
        effect_id: str,
        request_digest: str,
        prompt_path: str,
        prompt_digest: str,
        attachment_manifest_path: str | None = None,
        attachment_manifest_digest: str | None = None,
        attempt_generation: int = 1,
    ) -> GatewayExecutionRequest:
        args_list = [
            '-NoProfile', '-NonInteractive', '-File', self.config.driver_path,
            '-Mode', mode, '-EffectId', effect_id, '-RequestDigest', request_digest,
            '-PromptPath', self.config.windows_prompt_path(prompt_path),
            '-PromptDigest', prompt_digest, '-ProxyUrl', self.config.proxy_url,
            '-ExistingBrowserPolicy', self.config.existing_browser_policy,
        ]
        if (attachment_manifest_path is None) != (attachment_manifest_digest is None):
            raise ValueError('attachment manifest path and digest must be supplied together')
        if attachment_manifest_path is not None and attachment_manifest_digest is not None:
            args_list.extend([
                '-AttachmentManifestPath', self.config.windows_prompt_path(attachment_manifest_path),
                '-AttachmentManifestDigest', attachment_manifest_digest,
                '-StageRoot', self.config.windows_stage_root,
            ])
        return GatewayExecutionRequest(
            capability='execution.windows',
            request_id=self._request_id(
                mode, effect_id, request_digest, prompt_digest,
                attachment_manifest_digest, attempt_generation,
            ),
            workspace_id=self.config.workspace_id,
            executable=self.config.powershell_path,
            args=tuple(args_list), cwd_relative='.', context='active_user',
            timeout_ms=self.config.timeout_ms,
        )

    def _run(
        self,
        mode: str,
        *,
        effect_id: str,
        request_digest: str,
        prompt_path: str,
        prompt_digest: str,
        attachment_manifest_path: str | None = None,
        attachment_manifest_digest: str | None = None,
        attempt_generation: int = 1,
    ) -> dict:
        if mode == 'materialize':
            admitted, evidence, detail, contexts = self._active_user_admission()
            if not admitted:
                return {
                    'schemaVersion': 1, 'kind': 'ordivon.windows-user-browser-attempt',
                    'effectId': effect_id, 'standing': 'pre-effect-failed',
                    'providerResource': None, 'evidenceDigest': evidence, 'detail': detail,
                    'providerEffectAttempted': False, 'requiredContext': 'active_user',
                    'observedContexts': list(contexts),
                }
        request = self._execution_request(
            mode, effect_id=effect_id, request_digest=request_digest, prompt_path=prompt_path,
            prompt_digest=prompt_digest, attachment_manifest_path=attachment_manifest_path,
            attachment_manifest_digest=attachment_manifest_digest,
            attempt_generation=attempt_generation,
        )
        result = self.port.execute(request)
        if result.recovery_required:
            raise RuntimeError('Windows user-browser execution requires Runtime recovery')
        if result.exit_code != 0:
            raise RuntimeError(f'Windows user-browser execution failed with exit code {result.exit_code}')
        return self._parse_payload(self.port.read_stdout(result), effect_id=effect_id)

    @staticmethod
    def _pre_driver_parameter_binding_classifier(
        *, stdout: str, stderr: str
    ) -> str | None:
        if stdout.strip():
            return None
        if 'NamedParameterNotFound,windows_user_browser_chatgpt.ps1' not in stderr:
            return None
        if 'AttachmentManifestPath' in stderr:
            return 'powershell-attachment-parameter-binding-before-driver-entry'
        if 'ExistingBrowserPolicy' in stderr:
            return 'powershell-existing-browser-policy-parameter-binding-before-driver-entry'
        return None

    def _reconcile_prior_materialize_result(
        self,
        *,
        effect_id: str,
        request_digest: str,
        prompt_path: str,
        prompt_digest: str,
        attachment_manifest_path: str | None = None,
        attachment_manifest_digest: str | None = None,
        attempt_generation: int = 1,
    ) -> dict | None:
        """Recover an exact prior materialize result without redispatching provider work.

        The materialize Gateway request identity is deterministic over the effect/request/prompt,
        attachment manifest and effect generation. Resolving that exact request is therefore the
        authoritative response-loss recovery path. A successful owner Job already contains the
        driver receipt we need; replaying `-Mode reconcile` cannot recover a provider coordinate
        and must not replace owner-native terminal evidence.
        """
        request = self._execution_request(
            'materialize', effect_id=effect_id, request_digest=request_digest,
            prompt_path=prompt_path, prompt_digest=prompt_digest,
            attachment_manifest_path=attachment_manifest_path,
            attachment_manifest_digest=attachment_manifest_digest,
            attempt_generation=attempt_generation,
        )
        result = self.port.resolve_terminal(request)
        if result is None or result.recovery_required or result.exit_code is None:
            return None
        stdout = self.port.read_stdout(result)
        if result.exit_code == 0:
            return self._parse_payload(stdout, effect_id=effect_id)
        stderr = self.port.read_stderr(result)
        classifier = self._pre_driver_parameter_binding_classifier(
            stdout=stdout, stderr=stderr
        )
        if classifier is None:
            return None
        evidence_value = {
            'schemaVersion': 1,
            'kind': 'ordivon.user-browser-owner-native-pre-effect-evidence',
            'requestId': request.request_id, 'operationRef': result.operation_ref,
            'nativeId': result.native_id, 'exitCode': result.exit_code,
            'stdoutDigest': _digest_text(stdout), 'stderrDigest': _digest_text(stderr),
            'classifier': classifier,
        }
        evidence = _digest_text(json.dumps(evidence_value, sort_keys=True, separators=(',', ':')))
        detail_suffix = (
            'attachment-parameter-binding-failed-before-driver-entry'
            if classifier == 'powershell-attachment-parameter-binding-before-driver-entry'
            else 'existing-browser-policy-parameter-binding-failed-before-driver-entry'
        )
        return {
            'schemaVersion': 1, 'kind': 'ordivon.windows-user-browser-attempt',
            'effectId': effect_id, 'standing': 'pre-effect-failed',
            'providerResource': None, 'evidenceDigest': evidence,
            'detail': f'user-browser:prior-materialize-{detail_suffix}',
            'providerEffectAttempted': False,
        }


    @staticmethod
    def _parse_classification(raw: str) -> dict:
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines:
            raise RuntimeError('Windows user-browser classification returned no JSON receipt')
        try:
            payload = json.loads(lines[-1])
        except json.JSONDecodeError as error:
            raise RuntimeError('Windows user-browser classification returned invalid JSON') from error
        if not isinstance(payload, dict):
            raise RuntimeError('Windows user-browser classification must be an object')
        if payload.get('schemaVersion') != 1 or payload.get('kind') != 'ordivon.windows-user-browser-classification':
            raise RuntimeError('Windows user-browser classification identity is invalid')
        if payload.get('standing') not in {
            'READY',
            'AUTH_REQUIRED',
            'CHALLENGE_GATED',
            'BUSY',
            'CONTEXT_UNAVAILABLE',
            'UNKNOWN',
        }:
            raise RuntimeError('Windows user-browser classification standing is invalid')
        if payload.get('providerEffectAttempted') is not False:
            raise RuntimeError('Windows user-browser classification must remain pre-effect')
        detail = payload.get('detail')
        if not isinstance(detail, str) or not detail or detail != detail.strip():
            raise RuntimeError('Windows user-browser classification detail is invalid')
        return payload

    @staticmethod
    def _parse_session_export(raw: str) -> dict:
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines:
            raise RuntimeError('Windows user-browser session export returned no JSON receipt')
        try:
            payload = json.loads(lines[-1])
        except json.JSONDecodeError as error:
            raise RuntimeError('Windows user-browser session export returned invalid JSON') from error
        if not isinstance(payload, dict):
            raise RuntimeError('Windows user-browser session export must be an object')
        allowed = {
            'schemaVersion','kind','standing','bundleDigest','cookieCount','detailCode',
            'rawCredentialProjected','providerEffectAttempted','sendAttempted',
            'requiredContext','observedContexts','capabilityEvidenceDigest',
        }
        if set(payload) - allowed:
            raise RuntimeError('Windows user-browser session export exposed undeclared fields')
        if payload.get('schemaVersion') != 1 or payload.get('kind') != 'ordivon.windows-user-browser-session-export':
            raise RuntimeError('Windows user-browser session export identity is invalid')
        if payload.get('standing') not in {
            'EXPORTED','NO_SESSION_STATE','SOURCE_UNAVAILABLE','EXPORT_FAILED','CONTEXT_UNAVAILABLE'
        }:
            raise RuntimeError('Windows user-browser session export standing is invalid')
        if payload.get('rawCredentialProjected') is not False:
            raise RuntimeError('Windows user-browser session export projected raw credential state')
        if payload.get('providerEffectAttempted') is not False or payload.get('sendAttempted') is not False:
            raise RuntimeError('Windows user-browser session export violated pre-effect contract')
        count = payload.get('cookieCount')
        if type(count) is not int or count < 0:
            raise RuntimeError('Windows user-browser session export cookie count is invalid')
        digest = payload.get('bundleDigest')
        if payload.get('standing') == 'EXPORTED':
            if count < 1 or not isinstance(digest, str) or not digest.startswith('sha256:') or len(digest) != 71:
                raise RuntimeError('EXPORTED user-browser session receipt is incomplete')
        elif digest is not None:
            raise RuntimeError('non-EXPORTED session receipt must not expose a bundle digest')
        detail = payload.get('detailCode')
        if not isinstance(detail, str) or not detail or detail != detail.strip() or len(detail) > 128:
            raise RuntimeError('Windows user-browser session export detail code is invalid')
        return payload

    def export_session_state(self, *, bundle_path: str, export_id: str) -> dict:
        if not export_id or export_id != export_id.strip() or any(ch.isspace() for ch in export_id):
            raise ValueError('UserBrowser session export id must be non-empty and whitespace-free')
        admitted, evidence, detail, contexts = self._active_user_admission()
        if not admitted:
            return {
                'schemaVersion': 1,
                'kind': 'ordivon.windows-user-browser-session-export',
                'standing': 'CONTEXT_UNAVAILABLE',
                'bundleDigest': None,
                'cookieCount': 0,
                'detailCode': 'active-user-context-unavailable',
                'rawCredentialProjected': False,
                'providerEffectAttempted': False,
                'sendAttempted': False,
                'requiredContext': 'active_user',
                'observedContexts': list(contexts),
                'capabilityEvidenceDigest': evidence,
            }
        windows_bundle = self.config.windows_prompt_path(bundle_path)
        request_id = 'user-browser:session-export:' + _digest_text(
            '|'.join((export_id, windows_bundle))
        )[7:39]
        result = self.port.execute(
            GatewayExecutionRequest(
                capability='execution.windows',
                request_id=request_id,
                workspace_id=self.config.workspace_id,
                executable=self.config.powershell_path,
                args=(
                    '-NoProfile','-NonInteractive','-File',self.config.driver_path,
                    '-Mode','session-export','-SessionBundlePath',windows_bundle,
                    '-StageRoot',self.config.windows_stage_root,'-ProxyUrl',self.config.proxy_url,
                ),
                cwd_relative='.', context='active_user', timeout_ms=max(self.config.timeout_ms, 180_000),
            )
        )
        if result.recovery_required:
            raise RuntimeError('Windows user-browser session export requires Runtime recovery')
        if result.exit_code != 0:
            raise RuntimeError(f'Windows user-browser session export failed with exit code {result.exit_code}')
        return self._parse_session_export(self.port.read_stdout(result))

    def classify(self) -> dict:
        admitted, evidence, detail, contexts = self._active_user_admission()
        if not admitted:
            return {
                'schemaVersion': 1,
                'kind': 'ordivon.windows-user-browser-classification',
                'standing': 'CONTEXT_UNAVAILABLE',
                'detail': detail,
                'providerEffectAttempted': False,
                'requiredContext': 'active_user',
                'observedContexts': list(contexts),
                'capabilityEvidenceDigest': evidence,
            }
        request_id = 'user-browser:classify:' + _digest_text(
            '|'.join((self.config.workspace_id, self.config.driver_path, self.config.proxy_url))
        )[7:39]
        result = self.port.execute(
            GatewayExecutionRequest(
                capability='execution.windows',
                request_id=request_id,
                workspace_id=self.config.workspace_id,
                executable=self.config.powershell_path,
                args=(
                    '-NoProfile','-NonInteractive','-File',self.config.driver_path,
                    '-Mode','classify','-ProxyUrl',self.config.proxy_url,
                    '-ExistingBrowserPolicy',self.config.existing_browser_policy,
                ),
                cwd_relative='.',
                context='active_user',
                timeout_ms=self.config.timeout_ms,
            )
        )
        if result.recovery_required:
            raise RuntimeError('Windows user-browser classification requires Runtime recovery')
        if result.exit_code != 0:
            raise RuntimeError(f'Windows user-browser classification failed with exit code {result.exit_code}')
        return self._parse_classification(self.port.read_stdout(result))

    @staticmethod
    def _parse_output_observation(raw: str, *, effect_id: str, target_resource: str) -> dict:
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines:
            raise RuntimeError('Windows user-browser output observation returned no JSON receipt')
        try:
            payload = json.loads(lines[-1])
        except json.JSONDecodeError as error:
            raise RuntimeError('Windows user-browser output observation returned invalid JSON') from error
        if not isinstance(payload, dict) or payload.get('schemaVersion') != 1:
            raise RuntimeError('Windows user-browser output observation schema is invalid')
        if payload.get('kind') != 'ordivon.windows-user-browser-output-observation':
            raise RuntimeError('Windows user-browser output observation kind is invalid')
        if payload.get('effectId') != effect_id or payload.get('targetResource') != target_resource:
            raise RuntimeError('Windows user-browser output observation identity mismatch')
        if payload.get('providerEffectAttempted') is not False or payload.get('sendAttempted') is not False:
            raise RuntimeError('Windows user-browser output observation violated read-only contract')
        standing = payload.get('standing')
        if standing not in {
            'CAPTURED','CARRIER_UNAVAILABLE','AMBIGUOUS_CARRIER','TARGET_RESOURCE_MISMATCH',
            'EXPECTED_USER_TURN_NOT_VISIBLE','ASSISTANT_OUTPUT_NOT_COMPLETE','ASSISTANT_OUTPUT_EMPTY',
            'CONTEXT_UNAVAILABLE'
        }:
            raise RuntimeError('Windows user-browser output observation standing is invalid')
        output = payload.get('assistantOutput')
        output_digest = payload.get('assistantOutputDigest')
        if standing == 'CAPTURED':
            if not isinstance(output, str) or not output.strip():
                raise RuntimeError('CAPTURED output observation lacks assistant output')
            if not isinstance(output_digest, str) or not output_digest.startswith('sha256:'):
                raise RuntimeError('CAPTURED output observation lacks output digest')
        elif output is not None or output_digest is not None:
            raise RuntimeError('non-CAPTURED output observation must not expose assistant output')
        return payload

    @staticmethod
    def _parse_release_receipt(raw: str, *, effect_id: str, target_resource: str) -> dict:
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if not lines:
            raise RuntimeError('Windows user-browser release returned no JSON receipt')
        try:
            payload = json.loads(lines[-1])
        except json.JSONDecodeError as error:
            raise RuntimeError('Windows user-browser release returned invalid JSON') from error
        if not isinstance(payload, dict) or payload.get('schemaVersion') != 1:
            raise RuntimeError('Windows user-browser release schema is invalid')
        if payload.get('kind') != 'ordivon.windows-user-browser-release':
            raise RuntimeError('Windows user-browser release kind is invalid')
        if payload.get('effectId') != effect_id or payload.get('targetResource') != target_resource:
            raise RuntimeError('Windows user-browser release identity mismatch')
        if payload.get('providerEffectAttempted') is not False or payload.get('sendAttempted') is not False:
            raise RuntimeError('Windows user-browser release violated no-provider-effect contract')
        if payload.get('standing') not in {
            'RELEASED','ALREADY_RELEASED','CARRIER_UNAVAILABLE','AMBIGUOUS_CARRIER',
            'TARGET_RESOURCE_MISMATCH','OUTPUT_NOT_COMPLETE','RELEASE_INCOMPLETE','CONTEXT_UNAVAILABLE'
        }:
            raise RuntimeError('Windows user-browser release standing is invalid')
        return payload

    def _observation_request(
        self,
        mode: str,
        *,
        effect_id: str,
        request_digest: str,
        prompt_digest: str,
        target_resource: str,
        output_begin_marker: str | None = None,
        output_end_marker: str | None = None,
    ) -> GatewayExecutionRequest:
        if mode not in {'observe','release'}:
            raise ValueError('observation request mode must be observe or release')
        if (output_begin_marker is None) != (output_end_marker is None):
            raise ValueError('output markers must be provided together')
        for marker in (output_begin_marker, output_end_marker):
            if marker is not None and (
                not marker or marker != marker.strip() or len(marker.encode('utf-8')) > 160
            ):
                raise ValueError('output markers must be non-empty trimmed strings <= 160 bytes')
        request_id = 'user-browser:' + mode + ':' + _digest_text(
            '|'.join(
                (
                    effect_id,
                    request_digest,
                    prompt_digest,
                    target_resource,
                    output_begin_marker or '',
                    output_end_marker or '',
                )
            )
        )[7:39]
        args = [
            '-NoProfile','-NonInteractive','-File',self.config.driver_path,
            '-Mode',mode,'-EffectId',effect_id,'-RequestDigest',request_digest,
            '-PromptDigest',prompt_digest,'-TargetResource',target_resource,
            '-ProxyUrl',self.config.proxy_url,
        ]
        if output_begin_marker is not None:
            args.extend(
                (
                    '-OutputBeginMarker',
                    output_begin_marker,
                    '-OutputEndMarker',
                    output_end_marker,
                )
            )
        return GatewayExecutionRequest(
            capability='execution.windows', request_id=request_id,
            workspace_id=self.config.workspace_id, executable=self.config.powershell_path,
            args=tuple(args),
            cwd_relative='.', context='active_user', timeout_ms=max(self.config.timeout_ms, 210_000),
        )

    def observe_output(
        self,
        *,
        effect_id: str,
        request_digest: str,
        prompt_digest: str,
        target_resource: str,
        output_begin_marker: str | None = None,
        output_end_marker: str | None = None,
    ) -> dict:
        admitted, evidence, detail, contexts = self._active_user_admission()
        if not admitted:
            return {
                'schemaVersion': 1, 'kind': 'ordivon.windows-user-browser-output-observation',
                'effectId': effect_id, 'targetResource': target_resource, 'observedResource': None,
                'standing': 'CONTEXT_UNAVAILABLE', 'detail': detail,
                'expectedPromptDigest': prompt_digest, 'assistantOutput': None,
                'assistantOutputDigest': None, 'evidenceDigest': evidence,
                'providerEffectAttempted': False, 'composerFilled': False, 'sendAttempted': False,
                'observedContexts': list(contexts),
            }
        request = self._observation_request(
            'observe', effect_id=effect_id, request_digest=request_digest,
            prompt_digest=prompt_digest, target_resource=target_resource,
            output_begin_marker=output_begin_marker,
            output_end_marker=output_end_marker,
        )
        result = self.port.execute(request)
        if result.recovery_required:
            raise RuntimeError('Windows user-browser output observation requires Runtime recovery')
        if result.exit_code != 0:
            raise RuntimeError(f'Windows user-browser output observation failed with exit code {result.exit_code}')
        return self._parse_output_observation(
            self.port.read_stdout(result), effect_id=effect_id, target_resource=target_resource
        )

    def release(
        self, *, effect_id: str, request_digest: str, prompt_digest: str, target_resource: str
    ) -> dict:
        admitted, evidence, detail, contexts = self._active_user_admission()
        if not admitted:
            return {
                'schemaVersion': 1, 'kind': 'ordivon.windows-user-browser-release',
                'effectId': effect_id, 'targetResource': target_resource, 'observedResource': None,
                'standing': 'CONTEXT_UNAVAILABLE', 'detail': detail, 'evidenceDigest': evidence,
                'providerEffectAttempted': False, 'sendAttempted': False,
                'observedContexts': list(contexts),
            }
        request = self._observation_request(
            'release', effect_id=effect_id, request_digest=request_digest,
            prompt_digest=prompt_digest, target_resource=target_resource,
        )
        result = self.port.execute(request)
        if result.recovery_required:
            raise RuntimeError('Windows user-browser release requires Runtime recovery')
        if result.exit_code != 0:
            raise RuntimeError(f'Windows user-browser release failed with exit code {result.exit_code}')
        return self._parse_release_receipt(
            self.port.read_stdout(result), effect_id=effect_id, target_resource=target_resource
        )

    def materialize(self, **kwargs) -> dict:
        return self._run('materialize', **kwargs)

    def reconcile(self, **kwargs) -> dict:
        recovered = self._reconcile_prior_materialize_result(**kwargs)
        if recovered is not None:
            return recovered
        return self._run('reconcile', **kwargs)


__all__ = ['UserBrowserGatewayConfig', 'UserBrowserGatewayController']
