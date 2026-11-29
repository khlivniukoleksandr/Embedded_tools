# Git: щоденні команди
<!-- category: Програмне; tags: git commit branch merge rebase stash reset tag remote; summary: Щоденні команди, гілки, як виправити помилку, теги й великі бінарні файли. -->

## Щодня
```
git status
git add -p                         # додати зміни частинами
git commit -m "fix uart baud"
git pull --rebase
git push
git log --oneline --graph -20
git diff ; git diff --staged
```

## Гілки
```
git switch -c feature-x            # нова гілка
git switch main
git merge feature-x
git branch -d feature-x
```

## Виправити помилку
```
git commit --amend                 # змінити останній коміт (якщо ще не запушено)
git restore file.c                 # скасувати зміни у файлі
git restore --staged file.c        # прибрати з індексу
git revert <sha>                   # новий коміт, що скасовує старий (безпечно для запушеного)
git reset --soft HEAD~1            # розкомітити, зміни лишаються
git stash ; git stash pop          # відкласти зміни
git reflog                         # «машина часу»: куди вказував HEAD
```

## Теги й релізи
```
git tag v1.2.0 && git push origin v1.2.0
git describe --tags
```

## Великі бінарні файли
Не комітьте `build/`, `.pio/`, `*.bin` — додайте в `.gitignore`. Для великих файлів — Git LFS.
