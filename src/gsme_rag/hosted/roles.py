"""Server-owned company roles; private document ownership stays independent."""

import os

from fastapi import HTTPException


class CompanyRoles:
    def __init__(self, store, tenant):
        self.store, self.tenant = store, tenant

    def role(self, principal):
        if not principal.company_signed_in:
            raise HTTPException(401, "Sign in to use company services")
        with self.store.connect() as db:
            row = db.execute("SELECT role FROM company_members WHERE tenant_id=%s AND subject=%s",
                             (self.tenant, principal.subject)).fetchone()
        admins = {s.strip() for s in os.getenv("GSME_COMPANY_ADMIN_SUBJECTS", "").split(",") if s.strip()}
        # Explicit revocation wins; the configured owner UID remains admin even
        # if it first signed up before the bootstrap setting was configured.
        if row and row["role"] == "disabled":
            return "disabled"
        if principal.subject in admins:
            return "admin"
        if row:
            return row["role"]
        # Supabase principals are constructed only after the provider confirms
        # the email. New verified users get ordinary access, never admin access.
        return "member"

    def ensure_default_member(self, principal):
        """Persist the ordinary role for a verified Supabase account, idempotently."""
        if not principal.company_signed_in:
            raise HTTPException(401, "Sign in with a verified email to use company services")
        if self.role(principal) != "member":
            return self.role(principal)
        # Bootstrap administrators stay governed by the exact configured UID;
        # inserting a member row would shadow that explicit administrator role.
        admins = {s.strip() for s in os.getenv("GSME_COMPANY_ADMIN_SUBJECTS", "").split(",") if s.strip()}
        if principal.subject in admins:
            return "admin"
        with self.store.connect() as db:
            db.execute("""INSERT INTO company_members(tenant_id,subject,role)
                VALUES(%s,%s,'member') ON CONFLICT(tenant_id,subject) DO NOTHING""",
                       (self.tenant, principal.subject))
        return self.role(principal)

    def can_grant_admin(self, principal):
        """Only the configured workspace owner may promote another admin."""
        admins = {s.strip() for s in os.getenv("GSME_COMPANY_ADMIN_SUBJECTS", "").split(",") if s.strip()}
        return principal.subject in admins

    def require(self, principal, *allowed):
        role = self.role(principal)
        if role not in allowed:
            raise HTTPException(403, "Your company role does not allow this action")
        return role

    def assign(self, actor, subject, role):
        self.require(actor, "admin")
        if role == "admin" and not self.can_grant_admin(actor):
            raise HTTPException(403, "Only the designated workspace administrator can grant Admin access")
        if subject == actor.subject:
            raise HTTPException(409, "Use another administrator to change your own role")
        with self.store.connect() as db:
            db.execute("""INSERT INTO company_members(tenant_id,subject,role) VALUES(%s,%s,%s)
                ON CONFLICT(tenant_id,subject) DO UPDATE SET role=EXCLUDED.role,updated_at=now()""",
                       (self.tenant, subject, role))
            db.execute("INSERT INTO company_action_audit(tenant_id,actor_subject,action,target_id) VALUES(%s,%s,%s,%s)",
                       (self.tenant, actor.subject, "member.role." + role, subject))
