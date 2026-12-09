use super::*;

#[test]
fn mutation_failures_identify_the_exact_batch_item() {
    let sandbox = Sandbox::new("mutation-index");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-mutation-index".to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let error = mutate_workspace(
        &config,
        &WorkspaceMutateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-mutation-index".to_string(),
            mutations: vec![
                WorkspaceMutation {
                    relative_path: "new.txt".to_string(),
                    mode: WorkspaceMutationMode::Write,
                    content: "ok".to_string(),
                    expected_digest: None,
                    expected_text: None,
                },
                WorkspaceMutation {
                    relative_path: "missing.txt".to_string(),
                    mode: WorkspaceMutationMode::ReplaceExact,
                    content: "replacement".to_string(),
                    expected_digest: None,
                    expected_text: Some("old".to_string()),
                },
            ],
        },
    )
    .unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::WorkspacePathNotFound);
    assert_eq!(error.field.as_deref(), Some("mutations[1].relativePath"));
    assert!(!config
        .workspace_path("workspace-mutation-index")
        .join("new.txt")
        .exists());
}

#[test]
fn mutation_shape_errors_identify_the_exact_batch_item() {
    let base = WorkspaceMutateRequest {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: "workspace-shape-index".to_string(),
        mutations: vec![
            WorkspaceMutation {
                relative_path: "first.txt".to_string(),
                mode: WorkspaceMutationMode::Write,
                content: "first".to_string(),
                expected_digest: None,
                expected_text: None,
            },
            WorkspaceMutation {
                relative_path: "second.txt".to_string(),
                mode: WorkspaceMutationMode::ReplaceExact,
                content: "replacement".to_string(),
                expected_digest: None,
                expected_text: None,
            },
        ],
    };
    let missing_text = base.validate_shape().unwrap_err();
    assert_eq!(
        missing_text.field.as_deref(),
        Some("mutations[1].expectedText")
    );

    let invalid_digest = WorkspaceMutateRequest {
        mutations: vec![
            base.mutations[0].clone(),
            WorkspaceMutation {
                expected_digest: Some("not-a-digest".to_string()),
                expected_text: Some("old".to_string()),
                ..base.mutations[1].clone()
            },
        ],
        ..base.clone()
    }
    .validate_shape()
    .unwrap_err();
    assert_eq!(
        invalid_digest.field.as_deref(),
        Some("mutations[1].expectedDigest")
    );

    let duplicate = WorkspaceMutateRequest {
        mutations: vec![
            base.mutations[0].clone(),
            WorkspaceMutation {
                relative_path: "first.txt".to_string(),
                mode: WorkspaceMutationMode::Append,
                content: "again".to_string(),
                expected_digest: None,
                expected_text: None,
            },
        ],
        ..base
    }
    .validate_shape()
    .unwrap_err();
    assert_eq!(
        duplicate.field.as_deref(),
        Some("mutations[1].relativePath")
    );
}

#[test]
fn existing_mutation_requires_digest_before_exact_text_match() {
    let sandbox = Sandbox::new("mutation-preconditions");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-mutation-preconditions".to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let read = read_workspace_text(
        &config,
        &WorkspaceReadRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-mutation-preconditions".to_string(),
            relative_path: "README.md".to_string(),
            max_bytes: 1024,
        },
    )
    .unwrap();

    let without_digest = mutate_workspace(
        &config,
        &WorkspaceMutateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-mutation-preconditions".to_string(),
            mutations: vec![WorkspaceMutation {
                relative_path: "README.md".to_string(),
                mode: WorkspaceMutationMode::ReplaceExact,
                content: "replacement".to_string(),
                expected_digest: None,
                expected_text: Some("not-present".to_string()),
            }],
        },
    )
    .unwrap_err();
    assert_eq!(
        without_digest.field.as_deref(),
        Some("mutations[0].expectedDigest")
    );
    assert!(without_digest
        .message
        .contains("expectedDigest is required"));

    let wrong_text = mutate_workspace(
        &config,
        &WorkspaceMutateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-mutation-preconditions".to_string(),
            mutations: vec![WorkspaceMutation {
                relative_path: "README.md".to_string(),
                mode: WorkspaceMutationMode::ReplaceExact,
                content: "replacement".to_string(),
                expected_digest: Some(read.digest),
                expected_text: Some("not-present".to_string()),
            }],
        },
    )
    .unwrap_err();
    assert_eq!(
        wrong_text.field.as_deref(),
        Some("mutations[0].expectedText")
    );
    assert_eq!(
        fs::read_to_string(
            config
                .workspace_path("workspace-mutation-preconditions")
                .join("README.md")
        )
        .unwrap(),
        "baseline\n"
    );
}

#[test]
fn large_mutation_batch_preflights_atomically_without_cardinality_cap() {
    let sandbox = Sandbox::new("mutation-maximum-batch");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-mutation-maximum-batch";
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

    let mut mutations: Vec<_> = (0..31)
        .map(|index| WorkspaceMutation {
            relative_path: format!("generated-{index:02}.txt"),
            mode: WorkspaceMutationMode::Write,
            content: format!("generated-{index}\n"),
            expected_digest: None,
            expected_text: None,
        })
        .collect();
    mutations.push(WorkspaceMutation {
        relative_path: "README.md".to_string(),
        mode: WorkspaceMutationMode::ReplaceExact,
        content: "replacement\n".to_string(),
        expected_digest: None,
        expected_text: Some("baseline\n".to_string()),
    });
    assert_eq!(mutations.len(), 32);

    let error = mutate_workspace(
        &config,
        &WorkspaceMutateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            mutations: mutations.clone(),
        },
    )
    .unwrap_err();
    assert_eq!(error.field.as_deref(), Some("mutations[31].expectedDigest"));
    for index in 0..31 {
        assert!(!config
            .workspace_path(workspace_id)
            .join(format!("generated-{index:02}.txt"))
            .exists());
    }
    assert_eq!(
        fs::read_to_string(config.workspace_path(workspace_id).join("README.md")).unwrap(),
        "baseline\n"
    );

    mutations.push(WorkspaceMutation {
        relative_path: "overflow.txt".to_string(),
        mode: WorkspaceMutationMode::Write,
        content: "overflow\n".to_string(),
        expected_digest: None,
        expected_text: None,
    });
    let large = WorkspaceMutateRequest {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: workspace_id.to_string(),
        mutations,
    };
    assert_eq!(large.mutations.len(), 33);
    large.validate_shape().unwrap();
}

#[test]
fn workspace_batch_mutation_preflights_before_writing() {
    let sandbox = Sandbox::new("batch");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-batch".to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let read = read_workspace_text(
        &config,
        &WorkspaceReadRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-batch".to_string(),
            relative_path: "README.md".to_string(),
            max_bytes: 1024,
        },
    )
    .unwrap();
    let bad = WorkspaceMutateRequest {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: "workspace-batch".to_string(),
        mutations: vec![
            WorkspaceMutation {
                relative_path: "README.md".to_string(),
                mode: WorkspaceMutationMode::Append,
                content: "first\n".to_string(),
                expected_digest: Some(read.digest.clone()),
                expected_text: None,
            },
            WorkspaceMutation {
                relative_path: "missing.txt".to_string(),
                mode: WorkspaceMutationMode::ReplaceExact,
                content: "replacement".to_string(),
                expected_digest: None,
                expected_text: Some("missing".to_string()),
            },
        ],
    };
    assert_eq!(
        mutate_workspace(&config, &bad).unwrap_err().code,
        UniversalExecErrorCode::WorkspacePathNotFound
    );
    assert_eq!(
        fs::read_to_string(config.workspace_path("workspace-batch").join("README.md")).unwrap(),
        "baseline\n"
    );

    let result = mutate_workspace(
        &config,
        &WorkspaceMutateRequest {
            mutations: vec![
                WorkspaceMutation {
                    relative_path: "README.md".to_string(),
                    mode: WorkspaceMutationMode::Append,
                    content: "marker\n".to_string(),
                    expected_digest: Some(read.digest),
                    expected_text: None,
                },
                WorkspaceMutation {
                    relative_path: "tool.py".to_string(),
                    mode: WorkspaceMutationMode::Write,
                    content: "print('ok')\n".to_string(),
                    expected_digest: None,
                    expected_text: None,
                },
            ],
            ..bad
        },
    )
    .unwrap();
    assert_eq!(result.mutations.len(), 2);
    assert!(
        fs::read_to_string(config.workspace_path("workspace-batch").join("README.md"))
            .unwrap()
            .ends_with("marker\n")
    );
    assert_eq!(
        fs::read_to_string(config.workspace_path("workspace-batch").join("tool.py")).unwrap(),
        "print('ok')\n"
    );
}

#[test]
fn workspace_batch_crash_after_first_file_exact_replay_and_close_fence() {
    let sandbox = Sandbox::new("batch-crash-after-first");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let id = "workspace-batch-crash";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: 1,
            workspace_id: id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let before = "baseline\n";
    let after = "baseline\naccepted\n";
    let added = "print('committed once')\n";
    let request = WorkspaceMutateRequest {
        schema_version: 1,
        workspace_id: id.to_string(),
        mutations: vec![
            WorkspaceMutation {
                relative_path: "README.md".to_string(),
                mode: WorkspaceMutationMode::Append,
                content: "accepted\n".to_string(),
                expected_digest: Some(sha256_bytes(before.as_bytes())),
                expected_text: None,
            },
            WorkspaceMutation {
                relative_path: "tool.py".to_string(),
                mode: WorkspaceMutationMode::Write,
                content: added.to_string(),
                expected_digest: None,
                expected_text: None,
            },
        ],
    };
    // Crash state is generated from the exact preflight intent schema: durable
    // pending descriptor, first atomic file done, second file not created.
    let journal = serde_json::json!({
        "schemaVersion": 1,
        "workspaceId": id,
        "requestDigest": sha256_bytes(&serde_json::to_vec(&request).unwrap()),
        "entries": [
            {"relativePath":"README.md", "beforeContent":before,
             "beforeDigest":sha256_bytes(before.as_bytes()),
             "afterContent":after, "afterDigest":sha256_bytes(after.as_bytes())},
            {"relativePath":"tool.py", "beforeContent":null,
             "beforeDigest":null,
             "afterContent":added, "afterDigest":sha256_bytes(added.as_bytes())}
        ]
    });
    let intent = config
        .workspace_cache_path(id)
        .join("pending-mutation-v1.json");
    write_json_atomic(&intent, &journal).unwrap();
    fs::write(config.workspace_path(id).join("README.md"), after).unwrap();
    assert!(!config.workspace_path(id).join("tool.py").exists());

    let different = WorkspaceMutateRequest {
        mutations: vec![WorkspaceMutation {
            content: "NOT THE SAME REQUEST".to_string(),
            ..request.mutations[0].clone()
        }],
        ..request.clone()
    };
    assert_eq!(
        mutate_workspace(&config, &different).unwrap_err().code,
        UniversalExecErrorCode::WorkspaceMutationIncomplete
    );
    assert_eq!(
        remove_git_workspace(
            &config,
            &WorkspaceCloseRequest {
                age24_fence: None,
                schema_version: 1,
                workspace_id: id.to_string(),
                expected_source_state_digest: None,
                force: false,
                consumer_released: true
            }
        )
        .unwrap_err()
        .code,
        UniversalExecErrorCode::WorkspaceMutationIncomplete
    );
    assert!(!config.workspace_path(id).join("tool.py").exists());
    assert!(intent.exists());

    let recovered = mutate_workspace(&config, &request).unwrap();
    assert_eq!(recovered.mutations.len(), 2);
    assert_eq!(
        recovered.mutations[0].after_digest,
        sha256_bytes(after.as_bytes())
    );
    assert_eq!(
        fs::read_to_string(config.workspace_path(id).join("README.md")).unwrap(),
        after
    );
    assert_eq!(
        fs::read_to_string(config.workspace_path(id).join("tool.py")).unwrap(),
        added
    );
    assert!(!intent.exists(), "all-file readback clears durable intent");
}

#[test]
fn workspace_batch_crash_external_drift_keeps_intent_and_preserves_bytes() {
    let sandbox = Sandbox::new("batch-crash-drift");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let id = "workspace-batch-drift";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: 1,
            workspace_id: id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let request = WorkspaceMutateRequest {
        schema_version: 1,
        workspace_id: id.to_string(),
        mutations: vec![WorkspaceMutation {
            relative_path: "README.md".to_string(),
            mode: WorkspaceMutationMode::Append,
            content: "intent\n".to_string(),
            expected_digest: Some(sha256_bytes(b"baseline\n")),
            expected_text: None,
        }],
    };
    let after = "baseline\nintent\n";
    let journal = serde_json::json!({
        "schemaVersion":1,
        "workspaceId":id,
        "requestDigest":sha256_bytes(&serde_json::to_vec(&request).unwrap()),
        "entries":[{
            "relativePath":"README.md", "beforeContent":"baseline\n",
            "beforeDigest":sha256_bytes(b"baseline\n"),
            "afterContent":after, "afterDigest":sha256_bytes(after.as_bytes())
        }]
    });
    let intent = config
        .workspace_cache_path(id)
        .join("pending-mutation-v1.json");
    write_json_atomic(&intent, &journal).unwrap();
    let drift = "foreign writer must not be overwritten\n";
    fs::write(config.workspace_path(id).join("README.md"), drift).unwrap();

    assert_eq!(
        mutate_workspace(&config, &request).unwrap_err().code,
        UniversalExecErrorCode::WorkspaceMutationIncomplete
    );
    assert_eq!(
        fs::read_to_string(config.workspace_path(id).join("README.md")).unwrap(),
        drift
    );
    assert!(intent.exists());
    // External bytes cannot be adopted or destroyed in order to fake recovery.
    assert_eq!(
        remove_git_workspace(
            &config,
            &WorkspaceCloseRequest {
                age24_fence: None,
                schema_version: 1,
                workspace_id: id.to_string(),
                expected_source_state_digest: None,
                force: true,
                consumer_released: true
            }
        )
        .unwrap_err()
        .code,
        UniversalExecErrorCode::WorkspaceMutationIncomplete
    );
    assert!(config.workspace_path(id).exists());
}

#[cfg(unix)]
#[test]
fn workspace_write_and_mutation_preflight_reject_dangling_symlink_targets() {
    use std::os::unix::fs::symlink;

    let sandbox = Sandbox::new("workspace-dangling-write");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-dangling-write";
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
    let target = workspace.join("dangling-link.txt");
    symlink(sandbox.root.join("outside-nonexistent.txt"), &target).unwrap();

    let record = load_workspace_record(&config, workspace_id).unwrap();
    let preflight = preflight_workspace_write_path(&record, "dangling-link.txt").unwrap_err();
    assert_eq!(preflight.code, UniversalExecErrorCode::WorkspacePathDenied);

    let write = write_workspace_text(
        &config,
        &WorkspaceWriteRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            relative_path: "dangling-link.txt".to_string(),
            content: "must-not-write".to_string(),
            expected_digest: None,
        },
    )
    .unwrap_err();
    assert_eq!(write.code, UniversalExecErrorCode::WorkspacePathDenied);
    assert!(fs::symlink_metadata(&target)
        .unwrap()
        .file_type()
        .is_symlink());
    assert!(!sandbox.root.join("outside-nonexistent.txt").exists());

    let dangling_parent = workspace.join("dangling-parent");
    symlink(sandbox.root.join("missing-directory"), &dangling_parent).unwrap();
    let parent_error =
        preflight_workspace_write_path(&record, "dangling-parent/child.txt").unwrap_err();
    assert_eq!(
        parent_error.code,
        UniversalExecErrorCode::WorkspacePathDenied
    );
    let write_error = write_workspace_text(
        &config,
        &WorkspaceWriteRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            relative_path: "dangling-parent/child.txt".to_string(),
            content: "must-not-write".to_string(),
            expected_digest: None,
        },
    )
    .unwrap_err();
    assert_eq!(
        write_error.code,
        UniversalExecErrorCode::WorkspacePathDenied
    );
    assert!(fs::symlink_metadata(&dangling_parent)
        .unwrap()
        .file_type()
        .is_symlink());

    for relative_path in ["dangling-link.txt", "dangling-parent/child.txt"] {
        let mutation = mutate_workspace(
            &config,
            &WorkspaceMutateRequest {
                schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
                workspace_id: workspace_id.to_string(),
                mutations: vec![WorkspaceMutation {
                    relative_path: relative_path.to_string(),
                    mode: WorkspaceMutationMode::Write,
                    content: "not-a-file".to_string(),
                    expected_digest: None,
                    expected_text: None,
                }],
            },
        )
        .unwrap_err();
        assert_eq!(mutation.code, UniversalExecErrorCode::WorkspacePathDenied);
    }
}
