from django.urls import path
from . import views, assessment_views

urlpatterns = [
    path('chat/',         views.chat_view,          name='chat'),
    path('flashcards/',   views.flashcards_view,    name='flashcards'),
    path('quiz/',         views.quiz_view,           name='quiz'),
    path('quiz/batch/', views.quiz_batch_view),
    path('quiz/reading/', views.reading_quiz_view, name='reading_quiz'),
    path('listening/',    views.listening_view,      name='listening'),
    path('tts/',          views.tts_view,            name='tts'),
    path('quiz/check/',   views.check_answer_view,  name='check_answer'),
    path('progress/',     views.progress_view,       name='progress'),
    path('progress/get/', views.get_progress_view,  name='get_progress'),

    # ── Grading ───────────────────────────────────────────────
    path('grade/prompt/', views.grade_prompt_view,  name='grade_prompt'),
    path('grade/essay/',  views.grade_essay_view,   name='grade_essay'),
    path('grade/audio/',  views.grade_audio_view,   name='grade_audio'),
    path('grade/history/', views.submissions_view,  name='submissions'),

    # ── Assessments (Pre / Practice / Post) ──────────────────
    path('assessments/',                          assessment_views.overview_view),
    path('assessments/start/',                    assessment_views.start_view),
    path('assessments/<int:attempt_id>/',         assessment_views.state_view),
    path('assessments/<int:attempt_id>/answer/',  assessment_views.answer_view),
    path('assessments/<int:attempt_id>/audio/',   assessment_views.audio_view),
    path('assessments/<int:attempt_id>/next/',    assessment_views.next_view),
    path('assessments/<int:attempt_id>/listening/<int:number>/', assessment_views.listening_audio_view),
    path('assessments/<int:attempt_id>/results/', assessment_views.results_view),

    # ── Authentication ────────────────────────────────────────
    # Returns current logged in user info
    # React calls this on app load to check if user is logged in
    path('me/',           views.get_current_user,   name='current_user'),
]