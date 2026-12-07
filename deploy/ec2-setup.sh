#!/bin/bash
# Amazon Linux 2023 EC2에서 실행: Docker 설치 후 앱 기동
set -e
sudo dnf install -y docker
sudo systemctl enable --now docker
sudo usermod -aG docker ec2-user
sudo mkdir -p /usr/local/lib/docker/cli-plugins
sudo curl -SL https://github.com/docker/compose/releases/latest/download/docker-compose-linux-x86_64 -o /usr/local/lib/docker/cli-plugins/docker-compose
sudo chmod +x /usr/local/lib/docker/cli-plugins/docker-compose
echo "설치 완료. 로그아웃 후 다시 접속하고, 압축 푼 폴더에서: cp .env.sample .env && nano .env && sudo docker compose up -d --build"
