use super::*;

#[test]
fn workspace_close_force_false_preserves_gitignored_private_results() {
    let sandbox = Sandbox::new("close-ignored-private-research");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    fs::write(source.join(".gitignore"), "ignored_results/\n*.secret\n").unwrap();
    run_git(&source, ["add", ".gitignore"]);
    run_git(
        &source,
        ["commit", "-qm", "gitignore reproducible-only outputs"],
    );

    let config = sandbox.config();
    let id = "workspace-with-ignored-private-results";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let worktree = config.workspace_path(id);
    let private = worktree
        .join("ignored_results")
        .join("unique-research-data.txt");
    fs::create_dir_all(private.parent().unwrap()).unwrap();
    fs::write(&private, "DO_NOT_DELETE_PRIVATE_DATA").unwrap();
    fs::write(worktree.join("key.secret"), "DO_NOT_DELETE_PRIVATE_KEY").unwrap();
    assert_eq!(
        git_text(
            &worktree,
            ["status", "--porcelain=v1", "--untracked-files=normal"]
        ),
        ""
    );
    let request = WorkspaceCloseRequest {
        age24_fence: None,
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: id.to_string(),
        force: false,
        consumer_released: true,
        expected_source_state_digest: None,
    };
    let rejected = remove_git_workspace(&config, &request).unwrap_err();
    assert_eq!(rejected.code, UniversalExecErrorCode::WorkspaceDirty);
    assert!(
        rejected.message.contains("ignored_results") || rejected.message.contains("key.secret"),
        "native close must report the real excluded content: {}",
        rejected.message
    );
    assert_eq!(
        fs::read_to_string(&private).unwrap(),
        "DO_NOT_DELETE_PRIVATE_DATA"
    );
    assert_eq!(
        fs::read_to_string(worktree.join("key.secret")).unwrap(),
        "DO_NOT_DELETE_PRIVATE_KEY"
    );

    let authorized = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            force: true,
            ..request
        },
    )
    .unwrap();
    assert!(authorized.removed);
    assert!(!worktree.exists());
}

#[test]
fn workspace_close_rejects_dirty_state_unless_force_is_explicit() {
    let sandbox = Sandbox::new("safe-close");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-safe-close".to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path("workspace-safe-close");
    fs::write(workspace.join("README.md"), "dirty tracked\n").unwrap();
    fs::write(workspace.join("untracked.txt"), "untracked\n").unwrap();
    let error = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-safe-close".to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::WorkspaceDirty);
    assert!(error.message.contains("README.md"));
    assert!(error.message.contains("untracked.txt"));
    assert!(workspace.exists());

    let closed = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-safe-close".to_string(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert!(closed.removed);
    assert_eq!(
        closed.closure_disposition,
        WorkspaceClosureDisposition::Removed
    );
    assert!(!workspace.exists());
}

#[test]
fn workspace_close_distinguishes_already_absent_from_closed_tombstone() {
    let sandbox = Sandbox::new("close-already-absent");
    let config = sandbox.config();
    config.ensure_store().unwrap();
    let closed = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-never-created".to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert!(!closed.removed);
    assert_eq!(
        closed.closure_disposition,
        WorkspaceClosureDisposition::AlreadyAbsent
    );
    assert!(closed.source_state_digest.is_none());
}

#[test]
fn workspace_close_fences_exact_source_state_and_replays_tombstone() {
    let sandbox = Sandbox::new("close-source-state-fence");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-source-state-fence";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path(workspace_id);
    fs::write(workspace.join("README.md"), "verified state\n").unwrap();
    let verified = workspace_source_state_digest(&config, workspace_id).unwrap();
    fs::write(workspace.join("README.md"), "raced state\n").unwrap();

    let error = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: Some(verified),
        },
    )
    .unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::RevisionMismatch);
    assert!(workspace.exists());

    let current = workspace_source_state_digest(&config, workspace_id).unwrap();
    let first = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: Some(current.clone()),
        },
    )
    .unwrap();
    assert!(first.removed);
    assert_eq!(
        first.closure_disposition,
        WorkspaceClosureDisposition::Removed
    );
    assert_eq!(first.source_state_digest.as_deref(), Some(current.as_str()));

    let replay = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: Some(current.clone()),
        },
    )
    .unwrap();
    assert!(!replay.removed);
    assert_eq!(
        replay.closure_disposition,
        WorkspaceClosureDisposition::AlreadyClosed
    );
    assert_eq!(
        replay.source_state_digest.as_deref(),
        Some(current.as_str())
    );

    let mismatch = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: Some(sha256_bytes(b"another-state")),
        },
    )
    .unwrap_err();
    assert_eq!(mismatch.code, UniversalExecErrorCode::RevisionMismatch);
}

#[test]
fn clean_workspace_close_succeeds_without_force() {
    let sandbox = Sandbox::new("clean-close");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-clean-close".to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace_id = "workspace-clean-close";
    for cache in [
        config.workspace_cache_path(workspace_id),
        config.workspace_build_cache_path(workspace_id),
        config.workspace_tmp_path(workspace_id),
    ] {
        fs::create_dir_all(&cache).unwrap();
        fs::write(cache.join("cached"), b"cache").unwrap();
    }
    let tmp_presentation = config
        .workspace_tmp_presentation_path(workspace_id)
        .unwrap();
    // PG-only tests do not run the legacy execution-environment setup that
    // creates the short TMPDIR presentation root. Prepare this fixture
    // independently of other tests and their execution order.
    use std::os::unix::fs::DirBuilderExt;
    let parent = tmp_presentation.parent().unwrap();
    match fs::DirBuilder::new().mode(0o700).create(parent) {
        Ok(()) => {}
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {}
        Err(error) => panic!("create temporary presentation fixture: {error}"),
    }
    assert!(fs::symlink_metadata(parent).unwrap().file_type().is_dir());
    // The canonical store is unique to this Sandbox. Never unlink another
    // presentation to manufacture the test precondition.
    std::os::unix::fs::symlink(
        config.canonical_workspace_tmp_path(workspace_id).unwrap(),
        &tmp_presentation,
    )
    .unwrap();
    let closed = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert!(closed.removed);
    assert!(!config.workspace_cache_path(workspace_id).exists());
    assert!(!config.workspace_build_cache_path(workspace_id).exists());
    assert!(!config.workspace_tmp_path(workspace_id).exists());
    assert!(fs::symlink_metadata(&tmp_presentation).is_err());
}

#[test]
fn closed_workspace_tombstone_omits_redundant_identity_and_rejects_legacy_conflict() {
    let sandbox = Sandbox::new("closed-workspace-id-retirement");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-closed-id-retirement";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();

    let record_path = config.workspace_record_path(workspace_id);
    let mut tombstone: serde_json::Value =
        serde_json::from_slice(&fs::read(&record_path).unwrap()).unwrap();
    assert_eq!(tombstone["state"], "closed");
    assert!(
        tombstone.get("workspaceId").is_none(),
        "new closed tombstones must bind identity from record location"
    );

    tombstone["workspaceId"] = serde_json::Value::String("different-workspace".to_string());
    write_json_atomic(&record_path, &tombstone).unwrap();
    let error = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::MetadataCorrupt);
    assert_eq!(error.field.as_deref(), Some("workspaceId"));
}

#[test]
fn workspace_close_cache_failure_does_not_commit_closure() {
    let sandbox = Sandbox::new("close-cache-failure");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-cache-failure";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let cache_path = config.workspace_cache_path(workspace_id);
    fs::write(&cache_path, b"not-a-directory").unwrap();
    let error = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::IoError);
    assert!(config.workspace_path(workspace_id).is_dir());
    let record: serde_json::Value =
        serde_json::from_slice(&fs::read(config.workspace_record_path(workspace_id)).unwrap())
            .unwrap();
    assert_ne!(record["state"], "closed");
}

#[test]
fn workspace_close_preserves_changed_head_and_is_idempotent() {
    let sandbox = Sandbox::new("close-rescue-ref");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-close-rescue";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path(workspace_id);
    fs::write(
        workspace.join("README.md"),
        "committed result
",
    )
    .unwrap();
    run_git(&workspace, ["add", "README.md"]);
    run_git(&workspace, ["commit", "-qm", "detached result"]);
    let final_head = git_text(&workspace, ["rev-parse", "HEAD"]);

    let first = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert!(first.removed);
    assert_eq!(
        first.closure_disposition,
        WorkspaceClosureDisposition::Removed
    );
    assert!(!workspace.exists());
    assert_eq!(
        git_text(
            &source,
            ["rev-parse", "refs/ordivon/closed/workspace-close-rescue"]
        ),
        final_head
    );
    let tombstone: serde_json::Value =
        serde_json::from_slice(&fs::read(config.workspace_record_path(workspace_id)).unwrap())
            .unwrap();
    assert_eq!(tombstone["state"], "closed");
    assert!(tombstone.get("finalHead").is_none());
    assert!(tombstone.get("removalResult").is_none());
    assert!(tombstone.get("closedUnixMs").is_none());
    assert!(tombstone.get("sourceRepo").is_none());
    assert!(tombstone.get("sourceRevision").is_none());

    let second = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert!(!second.removed);
    assert_eq!(
        second.closure_disposition,
        WorkspaceClosureDisposition::AlreadyClosed
    );
    assert_eq!(
        create_git_workspace(
            &config,
            &GitWorkspaceCreateRequest {
                schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
                workspace_id: workspace_id.to_string(),
                source_repo: source.to_string_lossy().into_owned(),
                source_revision: "HEAD".to_string(),
            },
        )
        .unwrap_err()
        .code,
        UniversalExecErrorCode::WorkspaceExists
    );
}

#[test]
fn workspace_close_recovers_final_head_after_physical_removal() {
    let sandbox = Sandbox::new("close-crash-window");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-crash-window";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path(workspace_id);
    fs::write(workspace.join("README.md"), "detached result\n").unwrap();
    run_git(&workspace, ["add", "README.md"]);
    run_git(&workspace, ["commit", "-qm", "detached result"]);
    let final_head = git_text(&workspace, ["rev-parse", "HEAD"]);
    run_git(
        &source,
        [
            "update-ref",
            "refs/ordivon/closed/workspace-crash-window",
            &final_head,
        ],
    );
    run_git(
        &source,
        ["worktree", "remove", "--force", workspace.to_str().unwrap()],
    );

    let closed = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert!(!closed.removed);
    assert_eq!(
        closed.closure_disposition,
        WorkspaceClosureDisposition::RecoveredMissing
    );
    let tombstone: serde_json::Value =
        serde_json::from_slice(&fs::read(config.workspace_record_path(workspace_id)).unwrap())
            .unwrap();
    assert_eq!(tombstone["state"], "closed");
    assert!(tombstone.get("finalHead").is_none());
    assert!(tombstone.get("removalResult").is_none());
}

#[test]
fn workspace_close_unborn_head_is_force_only_and_cannot_fake_source_state() {
    let sandbox = Sandbox::new("close-unborn-head");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-unborn-head";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path(workspace_id);
    run_git(&workspace, ["switch", "--orphan", "repair-candidate"]);
    fs::write(workspace.join("unique-wip.txt"), "uncommitted evidence\n").unwrap();
    run_git(&workspace, ["add", "unique-wip.txt"]);
    let listed = git_text(&source, ["worktree", "list", "--porcelain"]);
    assert!(listed.contains("HEAD 0000000000000000000000000000000000000000"));

    let conservative = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap_err();
    assert_eq!(conservative.code, UniversalExecErrorCode::WorkspaceDirty);
    assert!(workspace.is_dir());

    let fenced = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: Some(sha256_bytes(b"unprovable-head")),
        },
    )
    .unwrap_err();
    assert_eq!(fenced.code, UniversalExecErrorCode::RevisionMismatch);
    assert!(workspace.join("unique-wip.txt").is_file());

    // A cleaner must not bypass an unreleased consumer merely because
    // corruption forces Git's recovery/removal path.
    let no_consumer_release = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: true,
            consumer_released: false,
            expected_source_state_digest: None,
        },
    )
    .unwrap_err();
    assert_eq!(
        no_consumer_release.code,
        UniversalExecErrorCode::WorkspaceStateMismatch
    );
    assert_eq!(
        no_consumer_release.field.as_deref(),
        Some("consumerReleased")
    );
    assert!(workspace.join("unique-wip.txt").is_file());

    let recovered = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert_eq!(
        recovered.closure_disposition,
        WorkspaceClosureDisposition::RecoveredMissing
    );
    assert_eq!(recovered.source_state_digest, None);
    assert!(recovered.removed);
    assert!(!workspace.exists());
    let tombstone: serde_json::Value =
        serde_json::from_slice(&fs::read(config.workspace_record_path(workspace_id)).unwrap())
            .unwrap();
    assert_eq!(tombstone["state"], "closed");
}

#[test]
fn workspace_close_force_recovers_residual_directory_after_git_worktree_metadata_loss() {
    let sandbox = Sandbox::new("close-missing-git-metadata");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-missing-git-metadata";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path(workspace_id);
    fs::write(workspace.join("RESIDUAL.txt"), "untracked residual\n").unwrap();

    fs::remove_file(workspace.join(".git")).unwrap();
    run_git(&source, ["worktree", "prune", "--expire", "now"]);
    assert!(workspace.is_dir());

    let conservative = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap_err();
    assert_eq!(conservative.code, UniversalExecErrorCode::WorkspaceDirty);
    assert!(workspace.is_dir());

    let fenced = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: Some(sha256_bytes(b"unprovable-state")),
        },
    )
    .unwrap_err();
    assert_eq!(fenced.code, UniversalExecErrorCode::RevisionMismatch);
    assert!(workspace.is_dir());

    // A cleaner must not bypass an unreleased consumer merely because
    // corruption forces Git's recovery/removal path.
    let no_consumer_release = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: true,
            consumer_released: false,
            expected_source_state_digest: None,
        },
    )
    .unwrap_err();
    assert_eq!(
        no_consumer_release.code,
        UniversalExecErrorCode::WorkspaceStateMismatch
    );
    assert_eq!(
        no_consumer_release.field.as_deref(),
        Some("consumerReleased")
    );
    assert!(workspace.join("RESIDUAL.txt").is_file());

    let recovered = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert!(recovered.removed);
    assert_eq!(
        recovered.closure_disposition,
        WorkspaceClosureDisposition::RecoveredMissing
    );
    assert!(!workspace.exists());
    let tombstone: serde_json::Value =
        serde_json::from_slice(&fs::read(config.workspace_record_path(workspace_id)).unwrap())
            .unwrap();
    assert_eq!(tombstone["state"], "closed");
}

#[test]
fn workspace_close_force_recovers_registered_worktree_with_broken_local_metadata() {
    let sandbox = Sandbox::new("close-registered-broken-metadata");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-registered-broken-metadata";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path(workspace_id);
    let canonical_workspace = fs::canonicalize(&workspace).unwrap();
    let registered_before = git_text(&source, ["worktree", "list", "--porcelain"]);
    assert!(registered_before.contains(canonical_workspace.to_string_lossy().as_ref()));
    fs::write(
        workspace.join(".git"),
        "gitdir: /definitely/missing/ordivon-worktree-metadata\n",
    )
    .unwrap();
    let registered_after = git_text(&source, ["worktree", "list", "--porcelain"]);
    assert!(registered_after.contains(canonical_workspace.to_string_lossy().as_ref()));

    let recovered = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert!(recovered.removed);
    assert_eq!(
        recovered.closure_disposition,
        WorkspaceClosureDisposition::RecoveredMissing
    );
    assert!(!workspace.exists());
}

#[test]
fn workspace_close_repairs_missing_directory_but_rejects_orphan_directory() {
    let sandbox = Sandbox::new("close-missing-directory");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-missing-directory";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path(workspace_id);
    run_git(
        &source,
        ["worktree", "remove", "--force", workspace.to_str().unwrap()],
    );
    let repaired = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert!(!repaired.removed);
    assert_eq!(
        repaired.closure_disposition,
        WorkspaceClosureDisposition::RecoveredMissing
    );
    let tombstone: serde_json::Value =
        serde_json::from_slice(&fs::read(config.workspace_record_path(workspace_id)).unwrap())
            .unwrap();
    assert_eq!(tombstone["state"], "closed");
    assert!(tombstone.get("removalResult").is_none());

    let orphan_id = "workspace-orphan-directory";
    config.ensure_store().unwrap();
    fs::create_dir_all(config.workspace_path(orphan_id)).unwrap();
    assert_eq!(
        remove_git_workspace(
            &config,
            &WorkspaceCloseRequest {
                age24_fence: None,
                schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
                workspace_id: orphan_id.to_string(),
                force: false,
                consumer_released: true,
                expected_source_state_digest: None,
            },
        )
        .unwrap_err()
        .code,
        UniversalExecErrorCode::MetadataCorrupt
    );
}

#[test]
fn workspace_close_missing_directory_rejects_recorded_sibling_identity() {
    let sandbox = Sandbox::new("close-missing-wrong-identity");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-missing-wrong-identity";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let record_path = config.workspace_record_path(workspace_id);
    let mut record: serde_json::Value =
        serde_json::from_slice(&fs::read(&record_path).unwrap()).unwrap();
    record["workspacePath"] = serde_json::Value::String(
        config
            .workspace_path("different-missing-workspace")
            .to_string_lossy()
            .into_owned(),
    );
    write_json_atomic(&record_path, &record).unwrap();
    run_git(
        &source,
        [
            "worktree",
            "remove",
            "--force",
            config.workspace_path(workspace_id).to_str().unwrap(),
        ],
    );

    let error = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::MetadataCorrupt);
    assert_eq!(error.field.as_deref(), Some("workspacePath"));
}

#[test]
fn workspace_close_accepts_identity_unknown_orphan_quarantine_tombstone() {
    let sandbox = Sandbox::new("close-orphan-quarantine-tombstone");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-quarantined-orphan";
    config.ensure_store().unwrap();
    let record_path = config.workspace_record_path(workspace_id);
    fs::write(
        &record_path,
        serde_json::to_vec(&serde_json::json!({
            "schemaVersion": UNIVERSAL_EXEC_SCHEMA_VERSION,
            "state": "closed",
            "workspaceId": workspace_id,
            "finalHead": null,
            "closedUnixMs": 1,
            "removalResult": "quarantined_orphan"
        }))
        .unwrap(),
    )
    .unwrap();

    let closed = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert!(!closed.removed);
    assert_eq!(
        closed.closure_disposition,
        WorkspaceClosureDisposition::AlreadyClosed
    );
    assert!(closed.source_state_digest.is_none());
    assert_eq!(
        create_git_workspace(
            &config,
            &GitWorkspaceCreateRequest {
                schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
                workspace_id: workspace_id.to_string(),
                source_repo: source.to_string_lossy().into_owned(),
                source_revision: "HEAD".to_string(),
            },
        )
        .unwrap_err()
        .code,
        UniversalExecErrorCode::WorkspaceExists
    );
}

#[test]
fn workspace_close_uses_live_git_identity_when_source_record_drifts() {
    let sandbox = Sandbox::new("close-source-drift");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-source-drift";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let record_path = config.workspace_record_path(workspace_id);
    let mut record: serde_json::Value =
        serde_json::from_slice(&fs::read(&record_path).unwrap()).unwrap();
    record["sourceRepo"] = serde_json::Value::String("/missing/legacy/source".to_string());
    write_json_atomic(&record_path, &record).unwrap();
    let closed = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
    assert!(closed.removed);
}

#[test]
fn workspace_continuation_requires_explicit_release_inside_retention_window() {
    let sandbox = Sandbox::new("workspace-consumer-continuation");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-consumer-continuation";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();

    // Concrete counterexample: first Job finished; a separate cleaner sees
    // a clean, idle worktree, but the same task still intends a second Job.
    let close_without_release = WorkspaceCloseRequest {
        age24_fence: None,
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: workspace_id.to_string(),
        force: false,
        consumer_released: false,
        expected_source_state_digest: Some(
            workspace_source_state_digest(&config, workspace_id).unwrap(),
        ),
    };
    let rejected = remove_git_workspace(&config, &close_without_release).unwrap_err();
    assert_eq!(
        rejected.code,
        UniversalExecErrorCode::WorkspaceStateMismatch
    );
    assert_eq!(rejected.field.as_deref(), Some("consumerReleased"));
    let forced_without_release = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            force: true,
            ..close_without_release.clone()
        },
    )
    .unwrap_err();
    assert_eq!(
        forced_without_release.code,
        UniversalExecErrorCode::WorkspaceStateMismatch
    );
    // Source and identity must remain usable for the next task operation.
    let still_open = config.workspace_path(workspace_id);
    assert!(still_open.exists());
    assert!(still_open.join("README.md").is_file());

    let authorized = WorkspaceCloseRequest {
        consumer_released: true,
        ..close_without_release.clone()
    };
    let closed = remove_git_workspace(&config, &authorized).unwrap();
    assert_eq!(
        closed.closure_disposition,
        WorkspaceClosureDisposition::Removed
    );
    let replay = remove_git_workspace(&config, &close_without_release).unwrap();
    assert_eq!(
        replay.closure_disposition,
        WorkspaceClosureDisposition::AlreadyClosed
    );
}
