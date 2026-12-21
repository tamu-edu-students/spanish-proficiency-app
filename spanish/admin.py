from django.contrib import admin

from .models import AssessmentAttempt, AssessmentResponse, UserProgress


@admin.register(UserProgress)
class UserProgressAdmin(admin.ModelAdmin):
    # time_multiplier: extended-time accommodation for assessments (1.5 = time and a half)
    list_display = ('netid', 'session_id', 'level', 'time_multiplier', 'last_practice')
    list_editable = ('time_multiplier',)
    search_fields = ('netid', 'session_id')


@admin.register(AssessmentAttempt)
class AssessmentAttemptAdmin(admin.ModelAdmin):
    list_display = ('netid', 'session_id', 'kind', 'form_id', 'section', 'started_at', 'finished_at')
    list_filter = ('kind', 'form_id')
    search_fields = ('netid', 'session_id')


@admin.register(AssessmentResponse)
class AssessmentResponseAdmin(admin.ModelAdmin):
    list_display = ('attempt', 'item', 'created_at', 'error')
    exclude = ('audio',)
