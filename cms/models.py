from django.contrib.auth.models import User
from django.db import models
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
