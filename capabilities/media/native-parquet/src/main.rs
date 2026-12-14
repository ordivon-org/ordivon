use arrow_json::ReaderBuilder;
use arrow_schema::{DataType, Field, Schema};
use clap::Parser;
use parquet::{
    arrow::ArrowWriter,
    basic::{Compression, ZstdLevel},
    file::properties::{WriterProperties, WriterVersion},
};
use serde::Deserialize;
use serde_json::{Map, Value};
use std::{
    error::Error,
    fs::{self, File},
    path::{Path, PathBuf},
    sync::Arc,
};
use tempfile::NamedTempFile;

#[derive(Parser)]
#[command(
    version,
    about = "Write a flat primitive Parquet file with explicit schema and nullability"
)]
struct Args {
    #[arg(long)]
    output: PathBuf,
    #[arg(long)]
    schema: PathBuf,
    #[arg(long)]
    rows: PathBuf,
}

#[derive(Deserialize)]
struct SchemaInput {
    columns: Vec<Column>,
}

#[derive(Deserialize)]
struct Column {
    name: String,
    #[serde(rename = "type")]
    kind: Primitive,
    nullable: bool,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum Primitive {
    Int64,
    String,
    Float64,
    Boolean,
}

impl From<Primitive> for DataType {
    fn from(value: Primitive) -> Self {
        match value {
            Primitive::Int64 => Self::Int64,
            Primitive::String => Self::Utf8,
            Primitive::Float64 => Self::Float64,
            Primitive::Boolean => Self::Boolean,
        }
    }
}

fn main() -> Result<(), Box<dyn Error>> {
    let args = Args::parse();
    let spec: SchemaInput = serde_json::from_reader(File::open(args.schema)?)?;
    let rows: Vec<Map<String, Value>> = serde_json::from_reader(File::open(args.rows)?)?;
    let schema = Arc::new(Schema::new(
        spec.columns
            .into_iter()
            .map(|col| Field::new(col.name, DataType::from(col.kind), col.nullable))
            .collect::<Vec<_>>(),
    ));
    let parent = args
        .output
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent)?;
    let mut output = NamedTempFile::new_in(parent)?;
    let props = WriterProperties::builder()
        .set_writer_version(WriterVersion::PARQUET_2_0)
        .set_compression(Compression::ZSTD(ZstdLevel::default()))
        .build();
    let mut writer = ArrowWriter::try_new(output.as_file_mut(), schema.clone(), Some(props))?;
    let mut decoder = ReaderBuilder::new(schema)
        .with_batch_size(8192)
        .build_decoder()?;
    for chunk in rows.chunks(8192) {
        decoder.serialize(chunk)?;
        if let Some(batch) = decoder.flush()? {
            writer.write(&batch)?;
        }
    }
    writer.close()?;
    output.as_file().sync_all()?;
    output.persist(args.output)?;
    Ok(())
}
