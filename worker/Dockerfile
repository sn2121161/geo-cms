FROM python:3.12-slim
COPY runner.py /runner.py
USER 65534:65534
ENTRYPOINT ["python","-I","-B","-S","/runner.py"]
