import { forwardRef, Module } from '@nestjs/common';
import { TypeOrmModule } from '@nestjs/typeorm';
import { RecommendationController } from './recommendation.controller';
import { RecommendationService } from './recommendation.service';
import { JwtStrategy } from 'src/utils/jwt.strategy';
import { RecommendationPrediction } from 'src/entities/recommendation-prediction.entity';
import { AppModule } from 'src/app.module';

@Module({
  imports: [
    TypeOrmModule.forFeature([RecommendationPrediction]),
    forwardRef(() => AppModule),
  ],
  controllers: [RecommendationController],
  providers: [RecommendationService, JwtStrategy],
  exports: [RecommendationService],
})
export class RecommendationModule {}
