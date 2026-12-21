from django.db import models


# User Progress
class UserProgress(models.Model):

    session_id    = models.CharField(max_length=100, unique=True)
    netid         = models.CharField(max_length=50, blank=True, default='')
    level         = models.CharField(max_length=5, default='B1')
    streak        = models.IntegerField(default=0)
    words_learned = models.IntegerField(default=0)
    accuracy      = models.FloatField(default=0.0)
    last_practice = models.DateTimeField(auto_now=True)
    created_at    = models.DateTimeField(auto_now_add=True)

    # Tracks last visit date for streak calculation across all browsers/devices
    last_visit    = models.DateField(null=True, blank=True)

    # Extended-time accommodation (e.g. 1.5) for assessments; set by staff in Django admin.
    time_multiplier = models.FloatField(default=1.0)

    class Meta:
        ordering = ['-last_practice']

    def __str__(self):
        identifier = self.netid if self.netid else self.session_id
        return f"{identifier} - Level {self.level}"


# Flashcard
class FlashCard(models.Model):

    session_id  = models.CharField(max_length=100)
    word        = models.CharField(max_length=200)
    translation = models.CharField(max_length=200)
    example     = models.TextField(blank=True)
    ease_factor = models.FloatField(default=2.5)
    interval    = models.IntegerField(default=1)
    repetitions = models.IntegerField(default=0)
    next_review = models.DateField(auto_now_add=True)

    def __str__(self):
        return f"{self.word} - {self.translation}"


# Conversation History
class ConversationMessage(models.Model):

    session_id = models.CharField(max_length=100)
    role       = models.CharField(max_length=10)
    content    = models.TextField()
    timestamp  = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['timestamp']

    def __str__(self):
        return f"{self.role}: {self.content[:50]}"

# Graded submission (essay or oral recording)
class Submission(models.Model):

    KINDS = [('essay', 'Essay'), ('audio', 'Audio')]

    session_id  = models.CharField(max_length=100)
    kind        = models.CharField(max_length=10, choices=KINDS)
    task        = models.JSONField(default=dict)        # the generated prompt this was graded against
    text        = models.TextField(blank=True)          # essay text, or audio transcription
    result      = models.JSONField()                    # full grading payload from Gemini
    total_score = models.IntegerField(default=0)
    # null = attempted before timing existed, so no duration was ever recorded
    duration_seconds = models.IntegerField(null=True, blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.kind} - {self.session_id} - {self.total_score}"


# Pre-generated task prompts, so the Writing/Oral screens don't wait on Gemini.
# One row is served and deleted per request; prompt_pool refills in the background.
class PromptPool(models.Model):

    kind       = models.CharField(max_length=10)               # essay / audio
    task_type  = models.CharField(max_length=20, blank=True)   # essay_type or oral_type
    level      = models.CharField(max_length=5)
    task       = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['kind', 'task_type', 'level'])]

    def __str__(self):
        return f"{self.kind}/{self.task_type}/{self.level}"


# ── Assessments (Pre / Practice / Post) ───────────────────────────────────────
# The forms themselves are fixed JSON files in spanish/assessments/forms/ (see assessments.py).
class AssessmentAttempt(models.Model):

    KINDS = [('pre', 'Pre-assessment'), ('practice', 'Practice'), ('post', 'Post-assessment')]

    session_id         = models.CharField(max_length=100, db_index=True)
    netid              = models.CharField(max_length=50, blank=True, default='')
    kind               = models.CharField(max_length=10, choices=KINDS)
    form_id            = models.CharField(max_length=20)          # e.g. pre_2
    section            = models.CharField(max_length=20)          # current section; '' once finished
    section_started_at = models.DateTimeField()
    time_multiplier    = models.FloatField(default=1.0)           # copied from UserProgress at start
    answers            = models.JSONField(default=dict)           # item id → choice / essay text
    started_at         = models.DateTimeField(auto_now_add=True)
    finished_at        = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-started_at']

    def __str__(self):
        return f"{self.netid or self.session_id} - {self.form_id}"


# One constructed response (essay or recording) of an attempt, graded in the background.
# Audio is kept (base64) only until it's graded, so a grader lost to an instance restart
# can be re-run instead of losing the student's answer.
class AssessmentResponse(models.Model):

    attempt    = models.ForeignKey(AssessmentAttempt, on_delete=models.CASCADE, related_name='responses')
    item       = models.CharField(max_length=30)                  # e.g. W1, O_qa
    text       = models.TextField(blank=True)                     # essay text
    audio      = models.JSONField(default=list)                   # [{ext, data}] until graded
    result     = models.JSONField(null=True, blank=True)          # grading payload
    error      = models.TextField(blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)      # a grader is working on it
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('attempt', 'item')]

    def __str__(self):
        return f"{self.attempt} - {self.item}"
