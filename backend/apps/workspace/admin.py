from django.contrib import admin

from .models import Team, TeamMember, Workspace, WorkspaceMember

admin.site.register(Workspace)
admin.site.register(WorkspaceMember)
admin.site.register(Team)
admin.site.register(TeamMember)
