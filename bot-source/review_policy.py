"""Explicit review permissions shared by ordinary tasks and workflow steps."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class ReviewPolicy:
    mode: str = 'creator_or_admin'
    role_ids: tuple[int, ...] = ()

    def __post_init__(self):
        if self.mode not in {'creator', 'creator_or_admin', 'creator_or_role'}:
            raise ValueError('驗收規則須為 creator、creator_or_admin 或 creator_or_role。')
        if any(type(role) is not int or role <= 0 for role in self.role_ids):
            raise ValueError('驗收身分組 ID 必須是正整數。')
        if self.mode == 'creator_or_role' and not self.role_ids:
            raise ValueError('creator_or_role 需要至少一個驗收身分組 ID。')

    @classmethod
    def from_values(cls, mode, roles, *, default):
        text = str(roles or '').strip()
        if text and not re.fullmatch(r'[0-9]+(?:\s*,\s*[0-9]+)*', text):
            raise ValueError('驗收身分組 ID 請使用逗號分隔的正整數。')
        return cls(str(mode or default).strip(), tuple(dict.fromkeys(int(x) for x in text.split(',') if x)))


def policy_for(bot, *, workflow=False):
    settings = getattr(bot, 'settings', None)
    name = 'workflow_review' if workflow else 'task_review'
    return getattr(settings, name, ReviewPolicy('creator' if workflow else 'creator_or_admin'))


def can_review(policy, member, creator_id):
    if int(member.id) == int(creator_id):
        return True
    if policy.mode == 'creator_or_admin':
        return bool(getattr(getattr(member, 'guild_permissions', None), 'manage_guild', False))
    if policy.mode == 'creator_or_role':
        return any(int(role.id) in policy.role_ids for role in getattr(member, 'roles', ()))
    return False


def review_description(policy):
    return {'creator': '任務建立者', 'creator_or_admin': '任務建立者或具有「管理伺服器」權限者',
            'creator_or_role': '任務建立者或設定的驗收身分組成員'}[policy.mode]
