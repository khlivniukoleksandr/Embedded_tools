# Git: everyday commands
<!-- category: Software; tags: git commit branch merge rebase stash reset tag remote; summary: Everyday commands, branches, fixing mistakes, tags and large binary files. -->

## Daily
```
git status
git add -p                         # stage changes piece by piece
git commit -m "fix uart baud"
git pull --rebase
git push
git log --oneline --graph -20
git diff ; git diff --staged
```

## Branches
```
git switch -c feature-x            # new branch
git switch main
git merge feature-x
git branch -d feature-x
```

## Fixing mistakes
```
git commit --amend                 # change the last commit (if not pushed yet)
git restore file.c                 # discard changes in a file
git restore --staged file.c        # unstage
git revert <sha>                   # new commit undoing an old one (safe after push)
git reset --soft HEAD~1            # uncommit, keep the changes
git stash ; git stash pop          # shelve changes
git reflog                         # "time machine": where HEAD has been
```

## Tags and releases
```
git tag v1.2.0 && git push origin v1.2.0
git describe --tags
```

## Large binaries
Don't commit `build/`, `.pio/`, `*.bin` — add them to `.gitignore`. Use Git LFS for big files.
