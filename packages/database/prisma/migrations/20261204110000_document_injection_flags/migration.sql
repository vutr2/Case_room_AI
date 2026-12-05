-- AlterTable
ALTER TABLE "ClinicalDocument" ADD COLUMN     "injectionFlags" TEXT[] DEFAULT ARRAY[]::TEXT[];

