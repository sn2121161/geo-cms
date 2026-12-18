from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone
from wagtail.models import Revision, RevisionMixin


class Device(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    encrypted = models.BinaryField(blank=True)
    last_step = models.BigIntegerField(default=-1)
    generation = models.PositiveIntegerField(default=0)


class Grant(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    category = models.CharField(max_length=20)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "category"], name="unique_scope")]


class Event(models.Model):
    created = models.DateTimeField(auto_now_add=True, db_index=True)
    actor = models.PositiveBigIntegerField(null=True)
    action = models.CharField(max_length=64)


class Attempt(models.Model):
    key = models.CharField(max_length=64, primary_key=True)
    count = models.PositiveIntegerField(default=0)
    until = models.DateTimeField(db_index=True)


class Topic(models.Model):
    name = models.CharField(max_length=100, unique=True)
    follow_up = models.DateField(null=True, blank=True)


class Article(RevisionMixin, models.Model):
    slug = models.CharField(max_length=200, unique=True)
    category = models.CharField(max_length=20)
    data = models.JSONField()
    status = models.CharField(default="草稿", max_length=20, db_index=True)
    topics = models.ManyToManyField(Topic, blank=True)
    baseline = models.CharField(max_length=64, blank=True)
    simulated_live = models.ForeignKey(Revision, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    def __str__(self):
        return self.slug

    @property
    def url(self):
        return f"/{self.category}/{self.slug}/"


class Decision(models.Model):
    revision = models.ForeignKey(Revision, on_delete=models.PROTECT)
    actor = models.ForeignKey(User, on_delete=models.PROTECT)
    result = models.CharField(max_length=16)
    note = models.TextField(blank=True)
    digest = models.CharField(max_length=64)
    created = models.DateTimeField(auto_now_add=True)


class Asset(models.Model):
    path = models.CharField(max_length=240, unique=True)
    category = models.CharField(max_length=20)
    alt = models.CharField(max_length=200)
    rights = models.CharField(max_length=200, blank=True)
    original = models.FileField(upload_to="original", blank=True)
    image = models.FileField(upload_to="webp")
    digest = models.CharField(max_length=64)


class Release(models.Model):
    actor = models.ForeignKey(User, on_delete=models.PROTECT)
    key = models.CharField(max_length=64, unique=True)
    state = models.CharField(max_length=24, db_index=True, default="已预约")
    due = models.DateTimeField(db_index=True)
    scheduled = models.BooleanField(default=False)
    attempt = models.PositiveSmallIntegerField(default=0)
    retry_at = models.DateTimeField(null=True)
    error = models.CharField(max_length=200, blank=True)
    head = models.CharField(max_length=64, blank=True)
    merged = models.CharField(max_length=64, blank=True)
    receipt = models.CharField(max_length=100, blank=True)
    created = models.DateTimeField(auto_now_add=True)


class Item(models.Model):
    batch = models.ForeignKey(Release, on_delete=models.PROTECT, related_name="items")
    article = models.ForeignKey(Article, on_delete=models.PROTECT)
    decision = models.ForeignKey(Decision, on_delete=models.PROTECT)
    manifest = models.JSONField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["batch", "article"], name="one_batch_article")]


class SiteVersion(models.Model):
    author = models.ForeignKey(User, on_delete=models.PROTECT)
    created = models.DateTimeField(auto_now_add=True)
    config = models.JSONField()
    applied = models.BooleanField(default=False)


class SiteState(models.Model):
    current = models.ForeignKey(SiteVersion, null=True, on_delete=models.PROTECT, related_name="+")
    preview = models.ForeignKey(SiteVersion, null=True, on_delete=models.PROTECT, related_name="+")


class Law(models.Model):
    slug = models.SlugField(unique=True)
    number = models.CharField(max_length=100, unique=True)
    title = models.CharField(max_length=200)
    issuer = models.CharField(max_length=150)
    market = models.CharField(max_length=80)
    product = models.CharField(max_length=100)
    kind = models.CharField(max_length=60)
    source = models.URLField(max_length=500)
    frequency = models.CharField(max_length=12, default="手动")
    next_check = models.DateTimeField(null=True, db_index=True)
    deleted_at = models.DateTimeField(null=True)
    deleted_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)

    def __str__(self):
        return f"{self.number} · {self.title}"


class Evidence(models.Model):
    digest = models.CharField(max_length=64, primary_key=True)
    size = models.PositiveBigIntegerField()
    payload = models.BinaryField(null=True)
    accessed = models.DateTimeField(default=timezone.now)
    online = models.BooleanField(default=True)


class EvidenceQuota(models.Model):
    serial = models.PositiveBigIntegerField(default=0)


class LawVersion(models.Model):
    law = models.ForeignKey(Law, on_delete=models.CASCADE, related_name="versions")
    evidence = models.ForeignKey(Evidence, on_delete=models.PROTECT)
    url = models.URLField(max_length=500)
    source_time = models.CharField(max_length=120, blank=True)
    fetched = models.DateTimeField(auto_now_add=True)
    text = models.TextField()
    form = models.CharField(max_length=30, default="正式文本")
    state = models.CharField(default="待核实", max_length=30)
    summary = models.TextField(blank=True)
    events = models.JSONField(default=list)
    relation = models.CharField(max_length=200, blank=True)
    topic_ids = models.JSONField(default=list)
    share_text = models.BooleanField(default=False)
    impact = models.CharField(max_length=10, default="中")
    decision = models.CharField(max_length=20, default="待复核", db_index=True)
    reviewer = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    verified = models.DateField(null=True)
    note = models.TextField(blank=True)


class LawLink(models.Model):
    version = models.ForeignKey(LawVersion, on_delete=models.CASCADE, related_name="links")
    article = models.ForeignKey(Article, on_delete=models.CASCADE)
    clause = models.CharField(max_length=120)


class LawCheck(models.Model):
    law = models.ForeignKey(Law, on_delete=models.CASCADE, related_name="checks")
    created = models.DateTimeField(auto_now_add=True)
    result = models.CharField(max_length=120)
    digest = models.CharField(max_length=64, blank=True)
    url = models.URLField(max_length=500, blank=True)
    source_time = models.CharField(max_length=120, blank=True)
    task_key = models.CharField(max_length=64, null=True, unique=True)


class LawParagraph(models.Model):
    version = models.ForeignKey(LawVersion, on_delete=models.CASCADE, related_name="paragraphs")
    position = models.PositiveIntegerField()
    normalized = models.TextField()
    terms = models.TextField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["version", "position"], name="law_paragraph_order")]


class Worker(models.Model):
    name = models.CharField(max_length=60, unique=True)
    kind = models.CharField(max_length=12)
    roles = models.JSONField(default=list)
    pairing = models.CharField(max_length=64, blank=True)
    expires = models.DateTimeField(null=True)
    digest = models.CharField(max_length=64, blank=True)
    revoked = models.DateTimeField(null=True)
    seen = models.DateTimeField(null=True)
    free = models.BigIntegerField(default=0)
    destination = models.CharField(max_length=160, blank=True)
    calls = models.IntegerField(default=0)
    window = models.DateTimeField(default=timezone.now)


class Role(models.Model):
    name = models.CharField(max_length=16, primary_key=True)
    prompt = models.TextField()
    version = models.PositiveIntegerField(default=1)
    tool = models.CharField(max_length=24, default="demo")
    model = models.CharField(max_length=80, default="offline")
    target = models.CharField(max_length=12, default="mac")
    seconds = models.PositiveIntegerField(default=120)
    cents = models.PositiveIntegerField(default=0)


class Workflow(models.Model):
    article = models.ForeignKey(Article, on_delete=models.PROTECT)
    revision = models.ForeignKey(Revision, on_delete=models.PROTECT)
    topic = models.ForeignKey(Topic, null=True, on_delete=models.PROTECT)
    plan = models.JSONField()
    state = models.CharField(max_length=20, default="排队")
    created = models.DateTimeField(auto_now_add=True)
    author = models.ForeignKey(User, on_delete=models.PROTECT)
    submitted = models.ForeignKey(Revision, null=True, related_name="+", on_delete=models.PROTECT)


class Job(models.Model):
    flow = models.ForeignKey(Workflow, related_name="jobs", on_delete=models.CASCADE)
    step = models.PositiveIntegerField()
    worker = models.ForeignKey(Worker, null=True, on_delete=models.PROTECT)
    target = models.CharField(max_length=12)
    state = models.CharField(max_length=20, default="排队", db_index=True)
    lease = models.CharField(max_length=64, blank=True)
    claim_key = models.CharField(max_length=64, null=True, unique=True)
    capabilities = models.JSONField(default=list)
    until = models.DateTimeField(null=True)
    started = models.DateTimeField(null=True)
    ended = models.DateTimeField(null=True)
    progress = models.PositiveSmallIntegerField(default=0)
    result = models.JSONField(default=dict)
    receipt = models.CharField(max_length=64, blank=True)
    error = models.CharField(max_length=60, blank=True)

    @property
    def stage(self):
        return self.flow.plan[self.step]

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["worker"], condition=models.Q(state="运行"), name="one_per_worker"),
            models.UniqueConstraint(fields=["target"], condition=models.Q(state="运行", target="server"),
                                    name="one_server"),
        ]


class Transfer(models.Model):
    worker = models.ForeignKey(Worker, on_delete=models.PROTECT)
    origin = models.CharField(max_length=12)
    key = models.CharField(max_length=64, unique=True)
    created = models.DateTimeField(auto_now_add=True)
    until = models.DateTimeField()
    estimate = models.BigIntegerField()
    state = models.CharField(max_length=20, default="待领取")
    checksum = models.CharField(max_length=64, blank=True)
    count = models.PositiveIntegerField(default=0)
    size = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["worker"], condition=models.Q(state__in=["待领取", "传输", "待校验"]),
                                    name="one_transfer"),
        ]


class MetricDaily(models.Model):
    source = models.CharField(max_length=20)
    day = models.DateField(db_index=True)
    sample = models.BooleanField(default=False)
    status = models.CharField(max_length=20)
    values = models.JSONField(default=dict)
    collected = models.DateTimeField(default=timezone.now)
    succeeded = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["source", "day", "sample"], name="daily_source")]


class ChannelRule(models.Model):
    kind = models.CharField(max_length=20, primary_key=True)
    email = models.BooleanField(default=False)
    feishu = models.BooleanField(default=False)


class Notice(models.Model):
    key = models.CharField(max_length=100)
    kind = models.CharField(max_length=20)
    recipient = models.ForeignKey(User, on_delete=models.CASCADE)
    category = models.CharField(max_length=20, blank=True)
    subject = models.CharField(max_length=100)
    path = models.CharField(max_length=160)
    created = models.DateTimeField(default=timezone.now, db_index=True)
    seen = models.BooleanField(default=False)
    sample = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["key", "recipient"], name="unique_recipient_event")]


class Delivery(models.Model):
    notice = models.ForeignKey(Notice, on_delete=models.CASCADE, related_name="deliveries")
    channel = models.CharField(max_length=10)
    state = models.CharField(default="待投递", max_length=16, db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    updated = models.DateTimeField(default=timezone.now)
    error = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["notice", "channel"], name="unique_delivery")]
