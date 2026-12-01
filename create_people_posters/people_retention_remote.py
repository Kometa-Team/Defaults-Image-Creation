"""Bounded GET-only publication and implementation proof."""
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
import unicodedata
from urllib.parse import quote

import requests
from create_people_posters.github_inventory_core import GitHubError, get_json, complete_tree
from create_people_posters.people_github import REPOSITORIES, auth_token
from create_people_posters.people_retention_state import RetentionBlocked

SOURCE_REPO = 'Kometa-Team/Defaults-Image-Creation'


class ReadOnlyGitHub:
    def __init__(self, session=None):
        self.session = session or requests.Session()
        self.session.headers.update({'Authorization':'Bearer '+auth_token(),
            'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28'})

    def get(self, repo, route):
        if repo not in {*REPOSITORIES.values(),SOURCE_REPO} or not route.startswith('/'):
            raise RetentionBlocked('GitHub repository/route outside retention allowlist')
        if any(c in route for c in ('\\','\r','\n','#')) or '..' in route.split('?')[0].split('/'):
            raise RetentionBlocked('Unsafe GitHub proof route')
        def bounded_sleep(seconds):
            if seconds>30: raise RetentionBlocked('Remote verification deferred by rate limit')
            time.sleep(seconds)
        try:
            return get_json(self.session, 'https://api.github.com/repos/'+repo+route,
                            sleep=bounded_sleep, attempts=3)
        except GitHubError as error:
            # The existing inventory walker discards the failed recursive
            # response and verifies every nonrecursive subtree instead.
            if (repo in REPOSITORIES.values()
                    and re.fullmatch(r'/git/trees/[0-9a-f]{40}\?recursive=1',route)
                    and error.status in {0,500,502,503,504}):
                raise
            raise RetentionBlocked('GitHub verification unavailable; retained') from None
        except Exception:
            raise RetentionBlocked('GitHub verification unavailable; retained') from None

    def head(self, repo):
        return self.get(repo, '/git/ref/heads/master')['object']['sha']

    def snapshot(self):
        result={}
        for style,repo in REPOSITORIES.items():
            head=self.head(repo)
            commit=self.get(repo,'/git/commits/'+head)
            tree=commit['tree']['sha']
            def get_tree(sha,recursive):
                return self.get(repo,'/git/trees/'+sha+('?recursive=1' if recursive else ''))
            rows=complete_tree(get_tree,tree)
            entries={r['path']:r for r in rows}
            if len(entries)!=len(rows): raise RetentionBlocked('Ambiguous remote tree paths')
            folded=[unicodedata.normalize('NFC',p).casefold() for p in entries]
            if len(set(folded))!=len(folded): raise RetentionBlocked('Ambiguous case in remote paths')
            result[repo]=dict(style=style,repo=repo,branch='master',head=head,tree=tree,entries=entries)
        self.confirm(result)
        return result

    def confirm(self, snapshot, repositories=None):
        for repo in repositories or snapshot.keys():
            if self.head(repo)!=snapshot[repo]['head']:
                raise RetentionBlocked('Remote head changed during verification; stop')

    def validate_implementation(self, approved_commit, source_root):
        # The argument comes from the operator, never from the checkout or the
        # persisted enrollment. An arbitrary SHA is not an approval by itself.
        if not isinstance(approved_commit,str) or not re.fullmatch('[0-9a-f]{40}',approved_commit):
            raise RetentionBlocked('Independent maintainer-approved commit required')
        if Path(source_root).resolve()!=Path(__file__).resolve().parents[1]:
            raise RetentionBlocked('Implementation checkout does not contain executing code')
        def git(*args):
            try:
                return subprocess.check_output(['git','--no-replace-objects',*args],cwd=source_root)
            except (OSError,subprocess.CalledProcessError):
                raise RetentionBlocked('Cannot verify implementation checkout') from None
        head=git('rev-parse','HEAD').decode('ascii').strip()
        tree=git('rev-parse','HEAD^{tree}').decode('ascii').strip()
        if head!=approved_commit or not re.fullmatch('[0-9a-f]{40}',tree):
            raise RetentionBlocked('Checkout is not the independently approved commit')
        commit=self.get(SOURCE_REPO,'/git/commits/'+approved_commit)
        if commit.get('sha')!=approved_commit or commit.get('tree',{}).get('sha')!=tree:
            raise RetentionBlocked('Approved commit or tree differs from GitHub')
        # Skip-worktree and assume-unchanged would hide modified tracked files.
        entries=git('ls-files','-v','-z').split(b'\0')
        if any(row and (row[:1]!=b'H') for row in entries):
            raise RetentionBlocked('Implementation index contains hidden or unmerged entries')
        if git('status','--porcelain','--untracked-files=all','--ignore-submodules=all'):
            raise RetentionBlocked('Implementation checkout has uncommitted changes')
        if git('ls-files','--others','--ignored','--exclude-standard','-z','--',
               ':(glob)*.py',':(glob)*.pyc',':(glob)*.pyd',':(glob)*.so',
               ':(glob)create_people_posters/**/*.py',':(glob)create_people_posters/**/*.pyc',
               ':(glob)create_people_posters/**/*.pyd',':(glob)create_people_posters/**/*.so'):
            raise RetentionBlocked('Ignored Python code can shadow the approved implementation')
        if git('rev-parse','HEAD').decode('ascii').strip()!=head:
            raise RetentionBlocked('Implementation HEAD changed during verification')
        return dict(head=head,implementation_head=head,tree=tree,verified_utc=time.time())


def exact_entry(snapshot,repo,path,blob,size=None):
    if repo not in REPOSITORIES.values() or repo not in snapshot:
        raise RetentionBlocked('Publication repository is not authorized')
    row=snapshot[repo]['entries'].get(path)
    if (not row or row.get('mode')!='100644' or row.get('type')!='blob' or row.get('sha')!=blob
            or (size is not None and row.get('size')!=size)):
        raise RetentionBlocked('Published artwork missing or changed: '+repo+'/'+path)
    return dict(repo=repo,path=path,blob=blob,head=snapshot[repo]['head'],tree=snapshot[repo]['tree'])
