// Deterministic changed-file triage and module-aware sharding: separates primary source files from lockfiles, snapshots,
// binaries, vendored code, and `.gitattributes` generated artefacts, groups large diffs into cohesive module shards,
// and collapses sharded reviewer passes back into one summary per specialist without hiding partial failures.
import type { AgentDefinition } from "@ctrlaltship/sdk";
import { partitionSourceFiles } from "@ctrlaltship/sdk/source-files";
import type { GitHubDiffHunk, GitHubPullRequestFile, GitHubPullRequestFiles } from "@ctrlaltship/sdk/github";
import { participantTitle } from "../../shared/participant-title.js";
import type { ChangedFileSummary, ReviewShard, SkippedFileSummary, TitledReview } from "./model.js";

const MAX_REVIEWABLE_SUMMARIES = 120;
const MAX_SKIPPED_SUMMARIES = 80;
const MAX_HUNKS_PER_SUMMARY = 12;
const DEFAULT_FILES_PER_SHARD = 15;
const MAX_SHARDS = 4;

export interface ReviewerSpecialist {
  readonly id: string;
  readonly profile: AgentDefinition;
}

export interface ReviewPassAssignment {
  readonly key: string;
  readonly focus: string;
  readonly profile: AgentDefinition;
  readonly shard: ReviewShard;
  readonly shardCount: number;
}

interface ShardBucket {
  readonly modules: string[];
  readonly files: ChangedFileSummary[];
}

export function triageChangedFiles(
  diffFiles: GitHubPullRequestFiles,
  gitattributesText = "",
): { reviewableFiles: ChangedFileSummary[]; skippedFiles: SkippedFileSummary[]; truncated: boolean } {
  const partitioned = partitionSourceFiles(diffFiles.files, (file) => file.filename, {
    ...(gitattributesText ? { gitattributesText } : {}),
  });
  return {
    reviewableFiles: partitioned.source.slice(0, MAX_REVIEWABLE_SUMMARIES).map(toChangedFileSummary),
    skippedFiles: partitioned.skipped.slice(0, MAX_SKIPPED_SUMMARIES).map(({ item, category }) => ({
      filename: item.filename,
      category,
    })),
    truncated: diffFiles.truncated || partitioned.source.length > MAX_REVIEWABLE_SUMMARIES,
  };
}

/** Group `files` into cohesive directory shards once a pull request touches more than `maxFilesPerShard` source files. */
export function buildReviewShards(files: readonly ChangedFileSummary[], maxFilesPerShard = DEFAULT_FILES_PER_SHARD): ReviewShard[] {
  if (files.length <= maxFilesPerShard) {
    return [{ id: "all", label: "All source changes", files }];
  }
  const shardCap = Math.min(MAX_SHARDS, Math.ceil(files.length / maxFilesPerShard));
  const targetSize = Math.ceil(files.length / shardCap);
  const buckets: ShardBucket[] = [];

  for (const [moduleKey, groupFiles] of groupByModule(files)) {
    for (let offset = 0; offset < groupFiles.length; offset += targetSize) {
      packSlice(buckets, moduleKey, groupFiles.slice(offset, offset + targetSize), targetSize, shardCap);
    }
  }
  return buckets.map(toReviewShard);
}

export function buildReviewAssignments(team: readonly ReviewerSpecialist[], shards: readonly ReviewShard[]): ReviewPassAssignment[] {
  const shardCount = shards.length;
  return team.flatMap((reviewer) =>
    shards.map((shard) => ({
      key: shardCount > 1 ? `${reviewer.id}-${shard.id}` : reviewer.id,
      focus: reviewer.id,
      profile: reviewer.profile,
      shard,
      shardCount,
    })),
  );
}

/**
 * Merge per-shard runs of one specialist into a single `TitledReview`: if any shard of that specialist failed, report
 * that specialist as failed so partial coverage is never recorded as complete success.
 */
export function collapseShardedReviews(team: readonly ReviewerSpecialist[], rawPasses: readonly TitledReview[]): TitledReview[] {
  if (rawPasses.length === team.length && rawPasses.every((pass) => !pass.shardId || pass.shardId === "all")) {
    return [...rawPasses];
  }
  return team.map((reviewer) => {
    const baseTitle = participantTitle(reviewer.id, "reviewer");
    const matching = rawPasses.filter((pass) => pass.focus === reviewer.id);
    const failedShard = matching.find((pass) => pass.outcome.status === "failed");
    if (matching.length === 0 || failedShard?.outcome.status === "failed") {
      return {
        focus: reviewer.id,
        title: baseTitle,
        outcome: failedShard?.outcome ?? { status: "failed", kind: "exhausted", message: "Review unavailable." },
      };
    }
    const succeeded = matching.flatMap((pass) => (pass.outcome.status === "succeeded" ? [pass.outcome.value] : []));
    return {
      focus: reviewer.id,
      title: baseTitle,
      outcome: {
        status: "succeeded",
        value: {
          findings: succeeded.flatMap((entry) => entry.findings).slice(0, 40),
          summary: succeeded
            .map((entry) => entry.summary)
            .join(" ")
            .slice(0, 2000),
        },
      },
    };
  });
}

function groupByModule(files: readonly ChangedFileSummary[]): [string, ChangedFileSummary[]][] {
  const byModule = new Map<string, ChangedFileSummary[]>();
  for (const file of files) {
    const key = moduleGroupKey(file.filename);
    const group = byModule.get(key) ?? [];
    group.push(file);
    byModule.set(key, group);
  }
  return [...byModule.entries()].sort(([left], [right]) => left.localeCompare(right));
}

function packSlice(buckets: ShardBucket[], moduleKey: string, slice: ChangedFileSummary[], targetSize: number, shardCap: number): void {
  const current = buckets.at(-1);
  const fitsCurrent = current !== undefined && current.files.length + slice.length <= targetSize;
  if (fitsCurrent || buckets.length >= shardCap) {
    if (current) {
      current.modules.push(moduleKey);
      current.files.push(...slice);
      return;
    }
  }
  buckets.push({ modules: [moduleKey], files: [...slice] });
}

function toReviewShard(bucket: ShardBucket, index: number): ReviewShard {
  const uniqueModules = [...new Set(bucket.modules)];
  const extra = uniqueModules.length > 2 ? ` (+${uniqueModules.length - 2})` : "";
  return { id: `shard-${index + 1}`, label: `${uniqueModules.slice(0, 2).join(", ")}${extra}`, files: bucket.files };
}

function moduleGroupKey(filename: string): string {
  const parts = filename.split("/").filter(Boolean);
  if (parts.length <= 1) return "(root)";
  if ((parts[0] === "packages" || parts[0] === "apps" || parts[0] === "services") && parts.length >= 3) {
    return `${parts[0]}/${parts[1]}`;
  }
  return parts[0] ?? "(root)";
}

function toChangedFileSummary(file: GitHubPullRequestFile): ChangedFileSummary {
  return {
    filename: file.filename,
    previousFilename: file.previousFilename,
    status: file.status,
    additions: file.additions,
    deletions: file.deletions,
    hunkRanges: file.hunks.slice(0, MAX_HUNKS_PER_SUMMARY).map(formatHunkRange),
  };
}

function formatHunkRange(hunk: GitHubDiffHunk): string {
  const left = hunk.left ? `-${hunk.left.start}..${hunk.left.end}` : "";
  const right = hunk.right ? `+${hunk.right.start}..${hunk.right.end}` : "";
  return [left, right].filter(Boolean).join(" ");
}
