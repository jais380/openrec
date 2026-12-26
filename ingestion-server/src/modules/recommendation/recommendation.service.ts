import { Injectable, NotFoundException } from '@nestjs/common';
import { InjectRepository } from '@nestjs/typeorm';
import { Repository } from 'typeorm';
import { RecommendationBulkDTO } from './recommendation.dto';
import { RecommendationPrediction } from 'src/entities/recommendation-prediction.entity';

@Injectable()
export class RecommendationService {
  constructor(
    @InjectRepository(RecommendationPrediction)
    private readonly recommendatioRepo: Repository<RecommendationPrediction>,
  ) {}

  async recordRecommendations(dto: RecommendationBulkDTO) {
    const rows = dto.recommendations.map(
      ({ projectId, userId, recommendedItemIds }) => ({
        projectId,
        userId,
        recommendedItemIds,
      }),
    );

    await this.recommendatioRepo.upsert(rows, {
      conflictPaths: ['projectId', 'userId'],
      skipUpdateIfNoValuesChanged: true,
    });

    return {
      message: 'Recommendations Recorded successfully',
      data: { upserted: rows.length },
    };
  }

  async getRecommendation(projectId: string, userId: string) {
    const result = await this.recommendatioRepo.findOneBy({
      projectId,
      userId,
    });
    if (!result)
      throw new NotFoundException('No recommendations for this user yet');
    return { message: 'Recommendations Fetched successfully', data: result };
  }
}
