# Reviewing generated code before submitting it. azos-review brief writes
# a "round" of a per-branch org brief for a commit range: a headless
# Claude session, given the diff and the agent transcripts that produced
# it, lays out the change as a tour ordered by risk, plus what to skip,
# what was guessed, and (with --fixes) how each PR review comment was
# answered. In Emacs, M-o a v shows a round on its magit diff, with the
# tour's stops and your notes drawn on the hunks (see emacs/config.org).
{...}: {
  config.flake.modules.homeManager.editor = {
    lib,
    config,
    pkgs,
    ...
  }: let
    cfg = config.azos.claude.review;
    review = pkgs.writers.writePython3Bin "azos-review" {flakeIgnore = ["E501" "W503" "W504"];} (
      builtins.replaceStrings ["@promptFile@"] ["${./brief-prompt.md}"]
      (builtins.readFile ./review.py)
    );
    skill = pkgs.writeText "review-brief.md" ''
      Write a review brief of recent changes in this repository, for the developer to review before submitting.

      Arguments: $ARGUMENTS

      ## Steps
      1. Run `azos-review brief $ARGUMENTS` in the background (a headless
         Claude reads the diff and transcripts; it takes a few minutes) and
         wait for it. It prints the brief's path last. Arguments it takes:
         a range (`since-last`, `pushed`, `branch`, `wip`, `A..B`), with
         none picking one; `--worktree` to include uncommitted changes;
         `--fixes [PR]` to organize the brief around the PR's review
         comments.
      2. Don't read the whole brief into this conversation. Read only the
         new round's `** Intent` and its `[#A]` tour headings.
      3. Reply in at most five lines: the path, the intent in a sentence,
         and the high-risk stops. Say it opens in Emacs with `M-o a v`.
    '';
  in {
    options.azos.claude.review.enable = lib.mkOption {
      default = config.azos.claude.enable;
      defaultText = lib.literalExpression "config.azos.claude.enable";
      type = lib.types.bool;
      description = ''
        azos-review and the /review-brief skill: org briefs for reviewing
        generated code by commit range, shown on magit diffs in Emacs
        (M-o a v). Review comments come from gh, glab, or a file named by
        AZOS_REVIEW_COMMENTS_FILE.
      '';
    };

    config = lib.mkIf (config.azos.claude.enable && cfg.enable) {
      home.packages = [review];
      azos.claude.globalSkills.review-brief = skill;
    };
  };
}
