use super::*;

#[test]
fn workspace_read_allows_relative_parent_symlink_that_stays_beneath_root() {
    let sandbox = Sandbox::new("workspace-read-relative-parent-symlink");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-read-relative-parent-symlink";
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
    fs::create_dir_all(workspace.join("real")).unwrap();
    fs::write(workspace.join("real/value.txt"), b"inside\n").unwrap();
    symlink("real", workspace.join("alias")).unwrap();

    let read = read_workspace_text(
        &config,
        &WorkspaceReadRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            relative_path: "alias/value.txt".to_string(),
            max_bytes: 1024,
        },
    )
    .unwrap();
    assert_eq!(read.content, "inside\n");

    let directory_error = read_workspace_text(
        &config,
        &WorkspaceReadRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            relative_path: "real".to_string(),
            max_bytes: 1024,
        },
    )
    .unwrap_err();
    assert_eq!(
        directory_error.code,
        UniversalExecErrorCode::WorkspacePathDenied
    );
}

#[test]
fn workspace_file_reads_exact_binary_bytes_with_nul() {
    let sandbox = Sandbox::new("workspace-file-binary");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-file-binary";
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
    fs::create_dir_all(workspace.join("out")).unwrap();
    let bytes = b"PK\x03\x04\0binary\xffpayload";
    fs::write(workspace.join("out/result.docx"), bytes).unwrap();
    let expected_digest = sha256_bytes(bytes);

    let read = read_workspace_file(
        &config,
        &WorkspaceFileRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            relative_path: "out/result.docx".to_string(),
            expected_digest: expected_digest.clone(),
            max_bytes: 1024,
        },
    )
    .unwrap();

    assert_eq!(read.bytes, bytes);
    assert_eq!(read.metadata.digest, expected_digest);
    assert_eq!(read.metadata.byte_length, bytes.len() as u64);
    assert_eq!(read.metadata.relative_path, "out/result.docx");
}

#[test]
fn workspace_file_fails_closed_on_digest_drift_symlink_and_size_limit() {
    let sandbox = Sandbox::new("workspace-file-boundaries");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-file-boundaries";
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
    fs::create_dir_all(workspace.join("out")).unwrap();
    let original = vec![0x5a; 2048];
    let path = workspace.join("out/blob.bin");
    fs::write(&path, &original).unwrap();
    let expected_digest = sha256_bytes(&original);

    let size_error = read_workspace_file(
        &config,
        &WorkspaceFileRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            relative_path: "out/blob.bin".to_string(),
            expected_digest: expected_digest.clone(),
            max_bytes: 1024,
        },
    )
    .unwrap_err();
    assert_eq!(size_error.code, UniversalExecErrorCode::OutputLimitExceeded);

    let replacement = vec![0x59; 2048];
    fs::write(&path, &replacement).unwrap();
    let drift = read_workspace_file(
        &config,
        &WorkspaceFileRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            relative_path: "out/blob.bin".to_string(),
            expected_digest,
            max_bytes: 4096,
        },
    )
    .unwrap_err();
    assert_eq!(drift.code, UniversalExecErrorCode::RevisionMismatch);
    assert_eq!(drift.field.as_deref(), Some("expectedDigest"));

    symlink("blob.bin", workspace.join("out/link.bin")).unwrap();
    let link_error = read_workspace_file(
        &config,
        &WorkspaceFileRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            relative_path: "out/link.bin".to_string(),
            expected_digest: sha256_bytes(&replacement),
            max_bytes: 4096,
        },
    )
    .unwrap_err();
    assert_eq!(link_error.code, UniversalExecErrorCode::WorkspacePathDenied);
}

#[test]
fn workspace_content_rejects_final_symlink_and_preserves_bounded_read() {
    let sandbox = Sandbox::new("workspace-content-fd-boundaries");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-content-fd-boundaries";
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
    fs::create_dir_all(workspace.join("out")).unwrap();
    let png = [b"\x89PNG\r\n\x1a\n".as_slice(), &vec![b'x'; 2048]].concat();
    fs::write(workspace.join("out/large.png"), &png).unwrap();
    symlink("large.png", workspace.join("out/link.png")).unwrap();

    let symlink_error = read_workspace_content(
        &config,
        &WorkspaceContentRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            relative_path: "out/link.png".to_string(),
            expected_digest: sha256_bytes(&png),
            max_bytes: 4096,
        },
    )
    .unwrap_err();
    assert_eq!(
        symlink_error.code,
        UniversalExecErrorCode::WorkspacePathDenied
    );

    let size_error = read_workspace_content(
        &config,
        &WorkspaceContentRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            relative_path: "out/large.png".to_string(),
            expected_digest: sha256_bytes(&png),
            max_bytes: 1024,
        },
    )
    .unwrap_err();
    assert_eq!(size_error.code, UniversalExecErrorCode::OutputLimitExceeded);
    assert_eq!(size_error.field.as_deref(), Some("maxBytes"));
}

#[test]
fn workspace_content_parent_symlink_swap_never_reads_outside_root() {
    use std::os::unix::fs::symlink;
    use std::sync::{Arc, Barrier};
    use std::thread;

    let sandbox = Sandbox::new("workspace-content-parent-symlink-swap");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-content-parent-symlink-swap";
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
    let inside_dir = workspace.join("inside");
    fs::create_dir_all(&inside_dir).unwrap();
    let inside = b"\x89PNG\r\n\x1a\ninside";
    fs::write(inside_dir.join("view.png"), inside).unwrap();

    let outside_dir = sandbox.root.join("outside");
    fs::create_dir_all(&outside_dir).unwrap();
    let outside = b"\x89PNG\r\n\x1a\noutside";
    fs::write(outside_dir.join("view.png"), outside).unwrap();

    let alias = workspace.join("alias");
    symlink("inside", &alias).unwrap();
    let barrier = Arc::new(Barrier::new(2));
    let stop = Arc::new(AtomicBool::new(false));
    let writer_barrier = Arc::clone(&barrier);
    let writer_stop = Arc::clone(&stop);
    let writer_alias = alias.clone();
    let writer_outside = outside_dir.clone();
    let writer = thread::spawn(move || {
        writer_barrier.wait();
        let mut outside_turn = true;
        while !writer_stop.load(Ordering::Relaxed) {
            let replacement = writer_alias.with_extension("swap");
            let _ = fs::remove_file(&replacement);
            if outside_turn {
                let _ = symlink(&writer_outside, &replacement);
            } else {
                let _ = symlink("inside", &replacement);
            }
            if replacement.exists() {
                let _ = fs::rename(&replacement, &writer_alias);
            }
            outside_turn = !outside_turn;
        }
    });

    barrier.wait();
    let outside_digest = sha256_bytes(outside);
    let mut denied = 0_u64;
    let mut mismatches = 0_u64;
    let mut missing = 0_u64;
    for _ in 0..20_000 {
        match read_workspace_content(
            &config,
            &WorkspaceContentRequest {
                schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
                workspace_id: workspace_id.to_string(),
                relative_path: "alias/view.png".to_string(),
                expected_digest: outside_digest.clone(),
                max_bytes: 1024,
            },
        ) {
            Ok(result) => {
                panic!(
                    "workspace.content escaped root under parent-symlink race: {} bytes digest {}",
                    result.metadata.byte_length, result.metadata.digest
                );
            }
            Err(error) => match error.code {
                UniversalExecErrorCode::WorkspacePathDenied => denied += 1,
                UniversalExecErrorCode::RevisionMismatch => mismatches += 1,
                UniversalExecErrorCode::WorkspacePathNotFound => missing += 1,
                other => panic!("unexpected race error {other:?}: {}", error.message),
            },
        }
    }
    stop.store(true, Ordering::Relaxed);
    writer.join().unwrap();
    eprintln!("parent-symlink-race denied={denied} mismatches={mismatches} missing={missing}");
    assert!(denied + mismatches + missing > 0);
}

#[test]
fn workspace_content_reads_exact_verified_png_bytes() {
    let sandbox = Sandbox::new("workspace-content-png");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-content-png".to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path("workspace-content-png");
    fs::create_dir_all(workspace.join("out")).unwrap();
    let png = b"\x89PNG\r\n\x1a\nverified-pixels";
    fs::write(workspace.join("out/view.png"), png).unwrap();
    let expected_digest = sha256_bytes(png);

    let read = read_workspace_content(
        &config,
        &WorkspaceContentRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-content-png".to_string(),
            relative_path: "out/view.png".to_string(),
            expected_digest: expected_digest.clone(),
            max_bytes: 1024,
        },
    )
    .unwrap();

    assert_eq!(read.bytes, png);
    assert_eq!(read.metadata.digest, expected_digest);
    assert_eq!(read.metadata.media_type, "image/png");
    assert_eq!(read.metadata.byte_length, png.len() as u64);
}

#[test]
fn workspace_read_never_follows_replaced_symlink_after_fd_binding() {
    let sandbox = Sandbox::new("workspace-read-toctou-probe");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-read-toctou-probe";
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
    let out = workspace.join("out");
    fs::create_dir_all(&out).unwrap();
    let target = out.join("view.txt");
    let safe_swap = out.join("safe.swap");
    let link_swap = out.join("link.swap");
    let outside = sandbox.root.join("outside.txt");
    let safe = b"workspace-safe\n";
    let escaped = b"outside-secret\n";
    fs::write(&target, safe).unwrap();
    fs::write(&outside, escaped).unwrap();

    let stop = Arc::new(AtomicBool::new(false));
    let attacker_stop = Arc::clone(&stop);
    let attacker_target = target.clone();
    let attacker_safe_swap = safe_swap.clone();
    let attacker_link_swap = link_swap.clone();
    let attacker_outside = outside.clone();
    let attacker = thread::spawn(move || {
        while !attacker_stop.load(Ordering::Relaxed) {
            fs::write(&attacker_safe_swap, safe).unwrap();
            fs::rename(&attacker_safe_swap, &attacker_target).unwrap();
            symlink(&attacker_outside, &attacker_link_swap).unwrap();
            fs::rename(&attacker_link_swap, &attacker_target).unwrap();
        }
    });

    let mut observed_escape = None;
    for iteration in 0..20_000_u64 {
        let result = read_workspace_text(
            &config,
            &WorkspaceReadRequest {
                schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
                workspace_id: workspace_id.to_string(),
                relative_path: "out/view.txt".to_string(),
                max_bytes: 1024,
            },
        );
        if let Ok(read) = result {
            if read.content.as_bytes() == escaped {
                observed_escape = Some(iteration);
                break;
            }
        }
        if iteration % 128 == 0 {
            thread::yield_now();
        }
    }
    stop.store(true, Ordering::Relaxed);
    attacker.join().unwrap();

    assert_eq!(
        observed_escape, None,
        "workspace.read returned bytes from outside the Workspace after FD binding"
    );
}

#[test]
fn workspace_content_never_follows_replaced_symlink_after_fd_binding() {
    let sandbox = Sandbox::new("workspace-content-toctou-probe");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-content-toctou-probe";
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
    let out = workspace.join("out");
    fs::create_dir_all(&out).unwrap();
    let target = out.join("view.png");
    let safe_swap = out.join("safe.swap");
    let link_swap = out.join("link.swap");
    let outside = sandbox.root.join("outside.png");
    let safe = b"\x89PNG\r\n\x1a\nworkspace-safe";
    let escaped = b"\x89PNG\r\n\x1a\noutside-secret";
    fs::write(&target, safe).unwrap();
    fs::write(&outside, escaped).unwrap();
    let escaped_digest = sha256_bytes(escaped);

    let stop = Arc::new(AtomicBool::new(false));
    let attacker_stop = Arc::clone(&stop);
    let attacker_target = target.clone();
    let attacker_safe_swap = safe_swap.clone();
    let attacker_link_swap = link_swap.clone();
    let attacker_outside = outside.clone();
    let attacker = thread::spawn(move || {
        while !attacker_stop.load(Ordering::Relaxed) {
            fs::write(&attacker_safe_swap, safe).unwrap();
            fs::rename(&attacker_safe_swap, &attacker_target).unwrap();
            symlink(&attacker_outside, &attacker_link_swap).unwrap();
            fs::rename(&attacker_link_swap, &attacker_target).unwrap();
        }
    });

    let mut observed_escape = None;
    for iteration in 0..20_000_u64 {
        let result = read_workspace_content(
            &config,
            &WorkspaceContentRequest {
                schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
                workspace_id: workspace_id.to_string(),
                relative_path: "out/view.png".to_string(),
                expected_digest: escaped_digest.clone(),
                max_bytes: 1024,
            },
        );
        if let Ok(read) = result {
            if read.bytes == escaped {
                observed_escape = Some(iteration);
                break;
            }
        }
        if iteration % 128 == 0 {
            thread::yield_now();
        }
    }
    stop.store(true, Ordering::Relaxed);
    attacker.join().unwrap();

    assert_eq!(
        observed_escape, None,
        "workspace.content returned bytes from outside the Workspace after FD binding"
    );
}

#[test]
fn workspace_content_rejects_noncanonical_uppercase_digest() {
    let request = WorkspaceContentRequest {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: "workspace-content-uppercase".to_string(),
        relative_path: "out/view.png".to_string(),
        expected_digest: format!("sha256:{}", "A".repeat(64)),
        max_bytes: 1024,
    };
    let error = request.validate_shape().unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::InvalidRequest);
    assert_eq!(error.field.as_deref(), Some("expectedDigest"));
}

#[test]
fn workspace_content_fails_closed_on_digest_drift_and_forged_image_type() {
    let sandbox = Sandbox::new("workspace-content-drift");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-content-drift".to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path("workspace-content-drift");
    fs::create_dir_all(workspace.join("out")).unwrap();
    let original = b"\x89PNG\r\n\x1a\nfirst";
    let replacement = b"\x89PNG\r\n\x1a\nsecond";
    let path = workspace.join("out/view.png");
    fs::write(&path, original).unwrap();
    let expected_digest = sha256_bytes(original);
    let observed_digest = sha256_bytes(replacement);
    fs::write(&path, replacement).unwrap();

    let drift = read_workspace_content(
        &config,
        &WorkspaceContentRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-content-drift".to_string(),
            relative_path: "out/view.png".to_string(),
            expected_digest: expected_digest.clone(),
            max_bytes: 1024,
        },
    )
    .unwrap_err();
    assert_eq!(drift.code, UniversalExecErrorCode::RevisionMismatch);
    assert_eq!(drift.field.as_deref(), Some("expectedDigest"));
    assert!(drift.message.contains(&expected_digest));
    assert!(drift.message.contains(&observed_digest));
    assert_ne!(expected_digest, observed_digest);

    fs::write(&path, b"not-a-png").unwrap();
    let forged_bytes = fs::read(&path).unwrap();
    let forged = read_workspace_content(
        &config,
        &WorkspaceContentRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-content-drift".to_string(),
            relative_path: "out/view.png".to_string(),
            expected_digest: sha256_bytes(&forged_bytes),
            max_bytes: 1024,
        },
    )
    .unwrap_err();
    assert_eq!(forged.code, UniversalExecErrorCode::InvalidRequest);
    assert_eq!(forged.field.as_deref(), Some("relativePath"));
}

#[test]
fn workspace_slice_returns_full_digest_and_utf8_safe_range() {
    let sandbox = Sandbox::new("slice");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-slice".to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let slice = read_workspace_slice(
        &config,
        &WorkspaceReadSliceRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-slice".to_string(),
            relative_path: "README.md".to_string(),
            offset: 0,
            max_bytes: 4,
        },
    )
    .unwrap();
    assert_eq!(slice.content, "base");
    assert!(!slice.eof);
    assert_eq!(slice.file_byte_length, 9);
    assert!(slice.file_digest.starts_with("sha256:"));
}

#[test]
fn workspace_slice_streams_large_file_while_preserving_whole_file_digest() {
    let sandbox = Sandbox::new("workspace-slice-large");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-slice-large".to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path("workspace-slice-large");
    let content = "abcdefgh".repeat(1_048_576);
    fs::write(workspace.join("large.txt"), content.as_bytes()).unwrap();
    let slice = read_workspace_slice(
        &config,
        &WorkspaceReadSliceRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-slice-large".to_string(),
            relative_path: "large.txt".to_string(),
            offset: 4_194_304,
            max_bytes: 16,
        },
    )
    .unwrap();
    assert_eq!(slice.content, &content[4_194_304..4_194_320]);
    assert_eq!(slice.file_byte_length, content.len() as u64);
    assert_eq!(slice.file_digest, sha256_bytes(content.as_bytes()));
    assert!(!slice.eof);
}

#[test]
fn workspace_slice_still_rejects_invalid_utf8_outside_requested_range() {
    let sandbox = Sandbox::new("workspace-slice-invalid-tail");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-slice-invalid-tail".to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path("workspace-slice-invalid-tail");
    fs::write(workspace.join("bad.txt"), b"visible-prefix\n\xff").unwrap();
    let error = read_workspace_slice(
        &config,
        &WorkspaceReadSliceRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-slice-invalid-tail".to_string(),
            relative_path: "bad.txt".to_string(),
            offset: 0,
            max_bytes: 7,
        },
    )
    .unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::ArtifactNotUtf8);
}
